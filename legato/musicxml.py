"""Write a two-staff piano score as MusicXML, which MuseScore opens directly."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from pathlib import Path

from .arrange import Block
from .theory import SYMBOLS, Key
from .transcription import STEPS_PER_BEAT, ChordChange, Note, Song

BARS_PER_LINE = 4
NOTES_PER_LINE = 50  # start a new line sooner when the melody is this busy
STAFF_HEIGHT_MM = 5.8  # small enough for four busy bars on a line
# Length in steps -> (note type, dots)
TYPES = {
    1: ("16th", 0),
    2: ("eighth", 0),
    3: ("eighth", 1),
    4: ("quarter", 0),
    6: ("quarter", 1),
    8: ("half", 0),
    12: ("half", 1),
    16: ("whole", 0),
}


ACCIDENTALS = {-2: "flat-flat", -1: "flat", 0: "natural", 1: "sharp", 2: "double-sharp"}


def split(start: int, length: int, bar_steps: int, rest: bool = False) -> list[tuple[int, int]]:
    """Cut a span inside one bar into note values that keep the beats readable."""
    pieces = []
    while length:
        offset = start % STEPS_PER_BEAT
        if offset % 2:  # odd sixteenth: go no further than the beat
            size = min(length, STEPS_PER_BEAT - offset)
        elif offset == 2:
            # An off-beat quarter is easy to read unless it hides the middle of the bar.
            crosses_middle = bar_steps == 16 and start == 6
            size = 4 if length == 4 and not crosses_middle and not rest else min(length, 2)
        elif rest or length < STEPS_PER_BEAT:
            size = min(length, STEPS_PER_BEAT)
            if rest and start == 0 and length == bar_steps:
                size = bar_steps
            elif rest and start % 8 == 0 and length >= 8 and bar_steps % 8 == 0:
                size = 8
        else:
            room = bar_steps - start if start % 8 == 0 or bar_steps == 12 else 12
            size = max(s for s in (4, 6, 8, 12, 16) if s <= min(length, room))
            if size == 6 and start % 8 and bar_steps == 16:
                size = 4
        pieces.append((start, size))
        start += size
        length -= size
    return pieces


def _add(parent, tag, content=None, /, **attributes):
    node = ET.SubElement(parent, tag, {k.replace("_", "-"): str(v) for k, v in attributes.items()})
    if content is not None:
        node.text = str(content)
    return node


def _spans(events: list[tuple[int, int, tuple[int, ...]]], bar: int, bar_steps: int):
    """Everything in one staff of one bar: (start, length, pitches, tied from, tied to)."""
    begin, end = bar * bar_steps, (bar + 1) * bar_steps
    position = begin
    out = []

    def rest_until(stop):
        for s, size in split(position - begin, stop - position, bar_steps, rest=True):
            out.append((s, size, (), False, False))

    for start, stop, pitches in events:
        if stop <= begin or start >= end or not pitches:
            continue
        a, b = max(start, begin), min(stop, end)
        if a > position:
            rest_until(a)
        for s, size in split(a - begin, b - a, bar_steps):
            out.append((s, size, pitches, begin + s > start, begin + s + size < stop))
        position = b
    if position < end:
        rest_until(end)
    return out


def _beams(spans, bar_steps: int) -> list[list[str]]:
    """Beam values per span: beam over a half bar of plain eighths, otherwise per beat."""

    def flags(span):
        name = TYPES.get(span[1], ("whole", 0))[0]
        return {"eighth": 1, "16th": 2}.get(name, 0) if span[2] else 0

    def window(span):
        if bar_steps % 8 == 0:
            half = span[0] // 8
            members = [s for s in spans if s[0] // 8 == half]
            if all(flags(s) == 1 and s[1] == 2 for s in members):
                return ("half", half)
        return ("beat", span[0] // STEPS_PER_BEAT)

    groups: list[list[int]] = []
    for i, span in enumerate(spans):
        joined = (
            groups
            and groups[-1][-1] == i - 1
            and flags(span)
            and window(spans[i - 1]) == window(span)
        )
        if joined:
            groups[-1].append(i)
        elif flags(span):
            groups.append([i])

    beams: list[list[str]] = [[] for _ in spans]
    for group in groups:
        if len(group) < 2:
            continue
        for level in (1, 2):
            for k, i in enumerate(group):
                if flags(spans[i]) < level:
                    continue
                before = k > 0 and flags(spans[group[k - 1]]) >= level
                after = k < len(group) - 1 and flags(spans[group[k + 1]]) >= level
                if before and after:
                    beams[i].append("continue")
                elif after:
                    beams[i].append("begin")
                elif before:
                    beams[i].append("end")
                else:
                    beams[i].append("backward hook" if k else "forward hook")
    return beams


def _key_signature(key: Key) -> dict[str, int]:
    """The alteration of each note name that the key signature changes."""
    if key.fifths >= 0:
        return dict.fromkeys("FCGDAEB"[: key.fifths], 1)
    return dict.fromkeys("BEADGCF"[: -key.fifths], -1)


def _write_notes(measure, spans, key: Key, bar_steps: int, staff: int, harmonies=()):
    signature = _key_signature(key)
    in_force: dict[tuple[str, int], int] = {}  # accidentals so far in this bar, per line or space
    beams = _beams(spans, bar_steps)
    voice = 1 if staff == 1 else 5
    for (start, size, pitches, tie_in, tie_out), beam in zip(spans, beams):
        for position, change in harmonies:
            if start <= position < start + size:
                _write_harmony(measure, change, key, position - start)
        for i, pitch in enumerate(pitches or (None,)):
            note = _add(measure, "note")
            if i:
                _add(note, "chord")
            accidental = None
            if pitch is None:
                full_bar = size == bar_steps
                _add(note, "rest", **({"measure": "yes"} if full_bar else {}))
            else:
                step, alter, octave = key.spell_midi(pitch)
                node = _add(note, "pitch")
                _add(node, "step", step)
                if alter:
                    _add(node, "alter", alter)
                _add(node, "octave", octave)
                # MuseScore works these out itself, but other programs only draw what is written.
                # A tied note keeps the accidental of the note it continues.
                if not tie_in and alter != in_force.get((step, octave), signature.get(step, 0)):
                    accidental = ACCIDENTALS[alter]
                    in_force[step, octave] = alter
            _add(note, "duration", size)
            if tie_in:
                _add(note, "tie", type="stop")
            if tie_out:
                _add(note, "tie", type="start")
            _add(note, "voice", voice)
            if pitch is not None or size != bar_steps:
                name, dots = TYPES[size]
                _add(note, "type", name)
                for _ in range(dots):
                    _add(note, "dot")
            if accidental:
                _add(note, "accidental", accidental)
            _add(note, "staff", staff)
            if i == 0:
                for number, value in enumerate(beam, 1):
                    _add(note, "beam", value, number=number)
            if tie_in or tie_out:
                notations = _add(note, "notations")
                if tie_in:
                    _add(notations, "tied", type="stop")
                if tie_out:
                    _add(notations, "tied", type="start")


def _write_harmony(measure, change: ChordChange, key: Key, offset: int):
    chord = change.chord
    if chord is None:
        _write_words(measure, "words", "N.C.", offset)
        return
    harmony = _add(measure, "harmony")
    step, alter = key.spell(chord.root)
    root = _add(harmony, "root")
    _add(root, "root-step", step)
    if alter:
        _add(root, "root-alter", alter)
    kind, text = SYMBOLS.get(chord.quality, ("other", chord.quality))
    _add(harmony, "kind", kind, text=text)
    if chord.bass:
        step, alter = key.spell((chord.root + chord.bass) % 12)
        bass = _add(harmony, "bass")
        _add(bass, "bass-step", step)
        if alter:
            _add(bass, "bass-alter", alter)
    if chord.quality == "sus4(b7)":
        degree = _add(harmony, "degree", print_object="no")
        _add(degree, "degree-value", 7)
        _add(degree, "degree-alter", 0)
        _add(degree, "degree-type", "add")
    if offset:
        _add(harmony, "offset", offset)


def _write_words(measure, tag: str, text: str, offset: int = 0):
    direction = _add(measure, "direction", placement="above")
    _add(_add(direction, "direction-type"), tag, text)
    if offset:
        _add(direction, "offset", offset)
    _add(direction, "staff", 1)


def _line_starts(song: Song, melody: list[Note]) -> set[int]:
    """Bars that begin a new line, not counting the first."""
    counts = [0] * song.n_bars
    for n in melody:
        counts[n.start // song.bar_steps] += 1
    starts, first = set(), 0
    for bar in range(1, song.n_bars):
        if bar - first == BARS_PER_LINE or sum(counts[first : bar + 1]) > NOTES_PER_LINE:
            starts.add(bar)
            first = bar
    return starts


def build(
    song: Song,
    melody: list[Note],
    chords: list[Block],
    title: str,
    artist: str = "",
    notes_by_bar: dict[int, str] | None = None,
) -> ET.ElementTree:
    score = ET.Element("score-partwise", version="3.1")
    _add(_add(score, "work"), "work-title", title)
    identification = _add(score, "identification")
    if artist:
        _add(identification, "creator", artist, type="composer")
    _add(_add(identification, "encoding"), "software", "Legato")
    scaling = _add(_add(score, "defaults"), "scaling")
    _add(scaling, "millimeters", STAFF_HEIGHT_MM)
    _add(scaling, "tenths", 40)
    part_list = _add(score, "part-list")
    score_part = _add(part_list, "score-part", id="P1")
    _add(score_part, "part-name", "Piano")
    _add(_add(score_part, "score-instrument", id="P1-I1"), "instrument-name", "Piano")
    _add(_add(score_part, "midi-instrument", id="P1-I1"), "midi-program", 1)
    part = _add(score, "part", id="P1")

    steps = song.bar_steps
    right = [(n.start, n.end, (n.pitch,)) for n in melody]
    left = [(b.start, b.end, b.pitches) for b in chords]
    section_marks = {}
    previous = None
    for bar, label in song.sections:
        if label != previous:
            section_marks[bar] = label.capitalize()
        previous = label

    line_starts = _line_starts(song, melody)
    for bar in range(song.n_bars):
        measure = _add(part, "measure", number=bar + 1)
        if bar in line_starts:
            _add(measure, "print", new_system="yes")
        if bar == 0:
            attributes = _add(measure, "attributes")
            _add(attributes, "divisions", STEPS_PER_BEAT)
            node = _add(attributes, "key")
            _add(node, "fifths", song.key.fifths)
            _add(node, "mode", song.key.mode)
            node = _add(attributes, "time")
            _add(node, "beats", song.beats_per_bar)
            _add(node, "beat-type", 4)
            _add(attributes, "staves", 2)
            for number, (sign, line) in enumerate((("G", 2), ("F", 4)), 1):
                clef = _add(attributes, "clef", number=number)
                _add(clef, "sign", sign)
                _add(clef, "line", line)
            direction = _add(measure, "direction", placement="above")
            metronome = _add(_add(direction, "direction-type"), "metronome")
            _add(metronome, "beat-unit", "quarter")
            _add(metronome, "per-minute", song.bpm)
            _add(direction, "staff", 1)
            _add(direction, "sound", tempo=song.bpm)
        if bar in section_marks:
            _write_words(measure, "rehearsal", section_marks[bar])
        if notes_by_bar and bar in notes_by_bar:
            _write_words(measure, "words", notes_by_bar[bar])
        harmonies = [(c.start - bar * steps, c) for c in song.chords if c.start // steps == bar]
        _write_notes(measure, _spans(right, bar, steps), song.key, steps, 1, harmonies)
        _add(_add(measure, "backup"), "duration", steps)
        _write_notes(measure, _spans(left, bar, steps), song.key, steps, 2)
        if bar == song.n_bars - 1:
            _add(_add(measure, "barline", location="right"), "bar-style", "light-heavy")
    return ET.ElementTree(score)


def write(tree: ET.ElementTree, path: str | Path) -> None:
    ET.indent(tree)
    doctype = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<!DOCTYPE score-partwise PUBLIC "-//Recordare//DTD MusicXML 3.1 Partwise//EN" '
        '"http://www.musicxml.org/dtds/partwise.dtd">\n'
    )
    Path(path).write_text(doctype + ET.tostring(tree.getroot(), encoding="unicode") + "\n", encoding="utf-8")
