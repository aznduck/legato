"""Reduce a transcription to a melody in the right hand and block chords in the left."""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, replace
from statistics import median

from .theory import Chord
from .transcription import STEPS_PER_BEAT, ChordChange, Note, Song, clock

LOWEST_BASS = 43  # G2; lower triads sound muddy
EMERGENCY_BASS = 36  # C2; only to stay out of the way of a low melody
HIGHEST_BASS = 57  # A3
MIDDLE_C = 60
LOWEST_BACKING = 48  # C3
HIGH_MELODY = 75.5  # a typical note above E flat 5 is high for the right hand
FAINT = 0.6  # below this, little sounds an octave under the melody, so it really is that high
BASS_FLOOR = 35  # B1, the lowest note when following the bass line
ABSENT = 0.2  # below this share there is no bass, only stray low sounds
FAST = 100  # BPM from which the left hand alternates in quarters, not eighths
LOUD = 0.65  # share of the loudest low end from which a bar counts as loud


@dataclass
class Bass:
    """The bass line of the recording, one entry per beat."""

    pitches: list[int | None]  # None where no bass is playing
    levels: list[float]  # loudness of the low end, where 1 is the loudest part


@dataclass
class Block:
    """One left-hand event: a chord, or a rest when there are no pitches."""

    start: int
    end: int
    pitches: tuple[int, ...]


@dataclass
class Suspect:
    change: ChordChange
    suggestion: Chord
    bar: int  # counted from 1


def choose_octave(song: Song, lower_octave: float | None = None) -> tuple[int, bool]:
    """How many octaves to move the melody, and whether that was a close call.

    Transcriptions often write the melody an octave above where a pianist would play it. It
    moves down when it lies high, unless the recording has little sound an octave below:
    `lower_octave` is how loud that octave is, compared with the melody as written.
    """
    line = melody_line(song)
    lead = [n for n in line if n.vocal] or line
    if not lead:
        return 0, False
    typical = _typical(lead)
    high = typical > HIGH_MELODY
    faint = lower_octave is not None and lower_octave < FAINT
    close = abs(typical - HIGH_MELODY) <= 1
    if high and lower_octave is not None:
        close = close or abs(lower_octave - FAINT) <= 0.2
    return (-1 if high and not faint else 0), close


def _typical(notes: list[Note], share: float = 0.5) -> int:
    """The pitch that `share` of the melody's time lies at or below. By default the median."""
    pitches = sorted(n.pitch for n in notes for _ in range(max(1, n.end - n.start)))
    return pitches[int((len(pitches) - 1) * share)]


def melody_line(song: Song, octave: int = 0, backing_octave: int | None = None) -> list[Note]:
    """One note at a time: the vocal line, and the instrumental line where nobody sings.

    `octave` moves the melody, and `backing_octave` its instrumental parts. Without the second,
    each instrumental section goes in the octave closest to the voice.
    """
    notes = sorted((replace(n) for n in song.notes), key=lambda n: (n.start, not n.vocal, -n.pitch))
    vocal = [n for n in notes if n.vocal]
    line: list[Note] = []
    for n in notes:
        if not n.vocal:
            if any(v.start < n.end and n.start < v.end for v in vocal):
                continue
            near = any(v.start - n.end < STEPS_PER_BEAT and n.start - v.end < STEPS_PER_BEAT for v in vocal)
            if near and n.end - n.start == 1:
                continue  # a sixteenth of accompaniment picked up beside the voice
        if line and line[-1].start == n.start:
            continue
        line.append(n)
    sung, played = [n for n in line if n.vocal], [n for n in line if not n.vocal]
    if not sung and backing_octave is None:
        backing_octave = octave
    if octave == backing_octave:
        _shift_octaves(song, line, octave)
    else:
        _shift_octaves(song, sung, octave)
        if backing_octave is None:
            voice = _typical(sung)
            for section in _by_section(song, played):
                # The upper notes decide, since they are the tune in a broken chord.
                top = _typical(section, 0.75)
                _shift_section(song, section, min((0, -1), key=lambda o: abs(top + 12 * o - voice)))
        else:
            _shift_octaves(song, played, backing_octave)
    for n, following in zip(line, line[1:] + [None]):
        limit = following.start if following else song.n_bars * song.bar_steps
        # Hold up to the next beat, so that rests only start on a beat.
        next_beat = -(-n.end // STEPS_PER_BEAT) * STEPS_PER_BEAT
        n.end = min(limit, next_beat)
    return line


def _shift_octaves(song: Song, line: list[Note], octave: int) -> None:
    """Move the melody by whole octaves, one section at a time."""
    for notes in _by_section(song, line):
        _shift_section(song, notes, octave)


def _by_section(song: Song, line: list[Note]) -> list[list[Note]]:
    """Group the notes by section. Neighbouring sections with the same label count as one.

    A pickup belongs to the section that it leads into.
    """
    starts = [
        bar * song.bar_steps
        for i, (bar, label) in enumerate(song.sections)
        if i == 0 or label != song.sections[i - 1][1]
    ]
    groups: dict[int, list[Note]] = {}
    for i, n in enumerate(line):
        j = i
        while (
            j + 1 < len(line)
            and line[j + 1].start - line[j].end < STEPS_PER_BEAT
            and line[j + 1].start <= n.start + song.bar_steps
        ):
            j += 1
        section = sum(s <= n.start for s in starts)
        upcoming = sum(s <= line[j].start for s in starts)
        in_last_bar = section < len(starts) and starts[section] - n.start <= song.bar_steps
        groups.setdefault(upcoming if in_last_bar else section, []).append(n)
    return list(groups.values())


def _shift_section(song: Song, notes: list[Note], octave: int) -> None:
    """Move one section, unless it would run into the left hand.

    It stays put if moving it down would centre it below middle C, and so does a single
    instrumental bar that would dip into the bass.
    """
    if octave < 0 and median(n.pitch for n in notes) + 12 * octave < MIDDLE_C:
        return
    too_low = {
        n.start // song.bar_steps
        for n in notes
        if octave < 0 and not n.vocal and n.pitch + 12 * octave < LOWEST_BACKING
    }
    for n in notes:
        if n.vocal or n.start // song.bar_steps not in too_low:
            n.pitch += 12 * octave


def find_suspects(song: Song) -> list[Suspect]:
    """Major chords outside the key that are minor when the same progression comes back.

    That is the mistake to look for, since the overtones of a strong bass note sound like a
    major third. Two places match when the chords before and after have the same roots. A
    chord that falls a fifth into the next one is left alone, as a normal dominant.
    """
    sounding = [c for c in song.chords if c.chord]
    groups: list[list[ChordChange]] = []
    for c in sounding:
        if groups and groups[-1][0].chord.root == c.chord.root:
            groups[-1].append(c)
        else:
            groups.append([c])

    def context(i: int):
        return tuple(g[0].chord.root for g in groups[i - 1 : i + 2])

    in_key: dict[tuple, Counter] = {}
    for i in range(1, len(groups) - 1):
        for c in groups[i]:
            if c.chord.fits(song.key) and 3 in c.chord.intervals:
                in_key.setdefault(context(i), Counter())[c.chord] += 1

    suspects = []
    for i in range(1, len(groups) - 1):
        for c in groups[i]:
            is_dominant = (groups[i + 1][0].chord.root - c.chord.root) % 12 == 5
            if (
                c.chord.quality != "maj"
                or c.chord.fits(song.key)
                or is_dominant
                or context(i) not in in_key
            ):
                continue
            suggestion = in_key[context(i)].most_common(1)[0][0]
            suspects.append(Suspect(c, suggestion, c.start // song.bar_steps + 1))
    return suspects


def left_hand(song: Song, melody: list[Note]) -> list[Block]:
    """A block chord per half bar, held when it does not change."""
    half = song.bar_steps // 2 if song.beats_per_bar % 2 == 0 else song.bar_steps
    end = song.n_bars * song.bar_steps
    blocks = []
    previous = 47
    last = None
    for start in range(0, end, half):
        stop = start + half
        chord = _main_chord(song.chords, start, stop, end)
        if start % song.bar_steps and chord == last:
            blocks[-1].end = stop
            continue
        last = chord
        if chord is None:
            blocks.append(Block(start, stop, ()))
            continue
        ceiling = min((n.pitch for n in melody if n.start < stop and n.end > start), default=127)
        pitches = _place(chord, previous, ceiling)
        previous = pitches[0]
        blocks.append(Block(start, stop, pitches))
    return blocks


def _main_chord(changes: list[ChordChange], start: int, stop: int, end: int) -> Chord | None:
    """The chord that sounds longest between start and stop; the earlier one on a tie."""
    best, best_length = None, 0
    for c, following in zip(changes, changes[1:] + [None]):
        until = following.start if following else end
        length = min(until, stop) - max(c.start, start)
        if length > best_length:
            best, best_length = c.chord, length
    return best


def _place(chord: Chord, previous: int, ceiling: int) -> tuple[int, ...]:
    """Pick the octave closest to the previous chord that stays below the melody."""
    shape = chord.hand_shape()
    roots = [chord.root + 12 * octave for octave in range(1, 6)]
    options = [tuple(root + n for n in shape) for root in roots]
    usual = [o for o in options if LOWEST_BASS <= o[0] <= HIGHEST_BASS]
    low = [o for o in options if EMERGENCY_BASS <= o[0] < LOWEST_BASS]
    clear = [o for o in usual if o[-1] < ceiling] or [o for o in low if o[-1] < ceiling]
    if clear:
        return min(clear, key=lambda o: abs(o[0] - previous))
    return min(usual)


def bass_left_hand(song: Song, melody: list[Note], bass: Bass, unit: int) -> list[Block]:
    """Follow the bass line of the recording. There is one bass note per `unit` steps.

    Loud bars get a bass note on the beat and a chord after it. Quieter bars hold each
    bass note with its fifth and octave. Bars without a bass get plain chords.
    """
    per_bar = song.bar_steps // unit
    pulse = STEPS_PER_BEAT if song.bpm >= FAST else STEPS_PER_BEAT // 2
    end = song.n_bars * song.bar_steps
    averages = [
        sum(bass.levels[b * per_bar : (b + 1) * per_bar]) / per_bar for b in range(song.n_bars)
    ]
    present = []
    for bar in range(song.n_bars):
        around = averages[max(0, bar - 1) : bar + 2]
        present.append(averages[bar] >= ABSENT and sum(around) / len(around) >= ABSENT)
    blocks: list[Block] = []
    for bar in range(song.n_bars):
        cells = []
        for i in range(bar * per_bar, (bar + 1) * per_bar):
            chord = _main_chord(song.chords, i * unit, (i + 1) * unit, end)
            upcoming = _main_chord(song.chords, (i + 1) * unit, (i + 2) * unit, end)
            pitch = bass.pitches[i] if present[bar] else None
            cells.append((chord, _bass_note(pitch, chord, upcoming)))
        # When few of the notes are roots, something else is drowning out the bass.
        roots = sum(note is not None and note % 12 == chord.root for chord, note in cells)
        if roots * 2 < per_bar:
            cells = [(c, None if note is None else _bass_note(c.root, c, c)) for c, note in cells]
        cells = _root_new_chords(cells)
        levels = bass.levels[bar * per_bar : (bar + 1) * per_bar]
        loud = median(levels) >= LOUD and median(levels[: per_bar // 2]) >= LOUD
        if not loud:
            cells = _drop_short_fifths(cells)
        i = 0
        while i < per_bar:
            j = i + 1
            while j < per_bar and cells[j] == cells[i]:
                j += 1
            start, stop = bar * song.bar_steps + i * unit, bar * song.bar_steps + j * unit
            chord, note = cells[i]
            if chord is None:
                blocks.append(Block(start, stop, ()))
            elif loud and note is not None:
                for k, at in enumerate(range(start, stop, pulse)):
                    upper = _upper_chord(chord, _lowest(melody, at, at + pulse)) if k % 2 else ()
                    blocks.append(Block(at, at + pulse, upper or (note,)))
            else:
                blocks.append(Block(start, stop, _held(chord, note, stop - start, _lowest(melody, start, stop))))
            i = j
    return blocks


def _root_new_chords(cells: list) -> list:
    """Start each new chord on its root, or on the bass note that its label names."""
    out = []
    for i, (chord, note) in enumerate(cells):
        if note is not None and (i == 0 or chord != cells[i - 1][0]):
            if (note - chord.root) % 12 not in (0, chord.bass):
                note = _bass_note(chord.root, chord, chord)
        out.append((chord, note))
    return out


def _drop_short_fifths(cells: list) -> list:
    """In held passages, keep the bass where it is instead of moving for a single beat."""
    out = list(cells)
    for i in range(1, len(out)):
        chord, note = out[i]
        alone = i + 1 == len(out) or out[i + 1][1] != note
        if note is not None and alone and out[i - 1][0] == chord and note % 12 != chord.root:
            out[i] = out[i - 1]
    return out


def _bass_note(pitch: int | None, chord: Chord | None, upcoming: Chord | None) -> int | None:
    """Trust a detected note that belongs to the chord or leads to the next; else use the root."""
    if pitch is None or chord is None:
        return None
    pc = pitch % 12
    if pc not in chord.pitch_classes and not (upcoming and pc == upcoming.root):
        pc = chord.root
    return BASS_FLOOR + (pc - BASS_FLOOR) % 12


def _held(chord: Chord, note: int | None, length: int, ceiling: int) -> tuple[int, ...]:
    if note is None:
        return _place(chord, 47, ceiling)
    fifth = chord.intervals[2]
    if note % 12 == chord.root and length >= STEPS_PER_BEAT:
        return (note, note + fifth, note + 12)
    return (note, note + 12)


def _upper_chord(chord: Chord, ceiling: int) -> tuple[int, ...]:
    """The chord as a close triad around middle C, below the melody."""
    triad = [chord.root + n for n in chord.intervals[:3]]
    options = []
    for turn in range(3):
        shape = triad[turn:] + [n + 12 for n in triad[:turn]]
        options += [tuple(n + 12 * octave for n in shape) for octave in range(2, 6)]
    fitting = [o for o in options if o[0] >= 46 and o[-1] < ceiling]
    return min(fitting, key=lambda o: abs(o[0] - 53), default=())


def _lowest(melody: list[Note], start: int, stop: int) -> int:
    return min((n.pitch for n in melody if n.start < stop and n.end > start), default=127)


def half_time(song: Song, melody: list[Note], bass: Bass | None) -> tuple[Song, list[Note], Bass | None]:
    """Write two bars as one at half the tempo, so eighth notes become sixteenths.

    Notes that would become 32nds are left out, which thins out fast runs. An empty bar is
    added in front if that makes more sections begin at the start of a bar.
    """
    if song.beats_per_bar != 4:
        raise ValueError("half time needs a song in 4/4")
    odd = sum(bar % 2 for bar, _ in song.sections if bar)
    even = sum(bar % 2 == 0 for bar, _ in song.sections if bar)
    lead = 1 if odd > even else 0
    shift = lead * song.bar_steps
    n_bars = -(-(song.n_bars + lead) // 2)
    line = [
        replace(n, start=(n.start + shift) // 2, end=-(-(n.end + shift) // 2))
        for n in melody
        if n.start % 2 == 0
    ]
    for n, following in zip(line, line[1:]):
        n.end = min(n.end, following.start)
        if following.start - n.end == 1:  # close the gap left by a dropped note
            n.end = following.start
    halved = replace(
        song, bpm=round(song.bpm / 2), n_bars=n_bars, notes=line,
        chords=[replace(c, start=(c.start + shift) // 2) for c in song.chords],
        # Report the bar numbers of the finished score.
        warnings=[
            re.sub(r"\bbar (\d+)", lambda m: f"bar {(int(m[1]) - 1 + lead) // 2 + 1}", w)
            for w in song.warnings
        ],
        sections=[((bar + lead) // 2 if bar else 0, label) for bar, label in song.sections],
    )
    if bass:
        beats = song.beats_per_bar
        tail = n_bars * 2 * beats - lead * beats - len(bass.pitches)
        bass = replace(
            bass,
            pitches=[None] * lead * beats + bass.pitches + [None] * tail,
            levels=[0.0] * lead * beats + bass.levels + [0.0] * tail,
        )
    return halved, line, bass


def describe(song: Song, suspects: list[Suspect], fixed: bool) -> list[str]:
    lines = list(song.warnings)
    for s in suspects:
        old, new = s.change.chord.label(song.key), s.suggestion.label(song.key)
        lines.append(
            f"{clock(s.change.time)} (bar {s.bar}): {old} is outside the key, and {new} is used "
            f"when this progression repeats. " + (f"Changed to {new}." if fixed else "Left as is.")
        )
    return lines
