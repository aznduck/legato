"""From a transcription, and optionally its recording, to a score.

`prepare` does the slow work once per song. `arrange` is quick and leaves its input alone, so it
can be called again with other choices.
"""

from __future__ import annotations

import xml.etree.ElementTree as ET
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path

from . import musicxml, transcription
from .arrange import (
    Bass,
    Block,
    bass_left_hand,
    choose_octave,
    describe,
    find_suspects,
    half_time as in_half_time,
    left_hand as block_chords,
    melody_line,
)
from .transcription import Note, Song


@dataclass(frozen=True)
class Prepared:
    """What the slow part found out about a song."""

    song: Song
    bass: Bass | None  # None without a recording
    bass_with_fixed_chords: Bass | None
    octave: int  # the melody octave chosen automatically
    octave_unsure: bool


@dataclass(frozen=True)
class Score:
    tree: ET.ElementTree
    song: Song  # its warnings list the places worth checking
    melody: list[Note]
    blocks: list[Block]
    left_hand: str  # "bass" or "blocks"
    melody_octave: int
    backing_octave: int | None  # None: each instrumental section follows the vocals


def prepare(events: str | Path, audio: str | Path | None = None, bpm: float | None = None) -> Prepared:
    """Read a song. Raises ValueError with a readable message if that fails."""
    if bpm and bpm == round(bpm):
        bpm = round(bpm)
    events = Path(events)
    song = _load(events, bpm)
    if audio is None:
        octave, unsure = choose_octave(song)
        return Prepared(song, None, None, octave, unsure)

    try:
        from . import recording, riffs
    except ImportError as error:
        raise ValueError("reading a recording needs numpy. Install it with: pip install numpy") from error
    try:
        samples = recording.read_audio(Path(audio))
    except (OSError, ValueError) as error:
        raise ValueError(f"could not read {audio}: {error}") from error
    tempo = bpm or recording.find_tempo(song, samples)
    if tempo:
        tempo = round(tempo) if abs(tempo - round(tempo)) < 0.05 else round(tempo, 1)
        song = riffs.correct_riffs(recording.align(_load(events, tempo), samples), samples)
    else:
        song.warnings.append("The tempo is not fixed, so the number of bars was not checked.")
    octave, unsure = choose_octave(song, recording.lower_octave(song, samples))
    bass = bass_with_fixed_chords = recording.bass_line(song, samples)
    if find_suspects(song):
        fixed = deepcopy(song)
        _fix(find_suspects(fixed))
        bass_with_fixed_chords = recording.bass_line(fixed, samples)
    return Prepared(song, bass, bass_with_fixed_chords, octave, unsure)


def arrange(
    prepared: Prepared,
    left_hand: str | None = None,
    melody_octave: int | None = None,
    backing_octave: int | None = None,
    half_time: bool = False,
    fix_chords: bool = False,
    marking: str = "",
    title: str = "Untitled",
    artist: str = "",
) -> Score:
    """Write the score.

    `left_hand` is "bass" (the default with a recording) or "blocks". An octave of None is
    chosen automatically. Raises ValueError if the choices do not fit the song.
    """
    if left_hand is None:
        left_hand = "bass" if prepared.bass else "blocks"
    if left_hand not in ("bass", "blocks"):
        raise ValueError(f"unknown left hand: {left_hand}")
    if left_hand == "bass" and not prepared.bass:
        raise ValueError("the real bass needs a recording")

    song = deepcopy(prepared.song)
    suspects = find_suspects(song)
    song.warnings = describe(song, suspects, fix_chords)
    if fix_chords:
        _fix(suspects)
    if melody_octave is None and prepared.octave_unsure:
        song.warnings.append("The melody's octave was a close call. Check that it is not too high or too low.")

    octave = prepared.octave if melody_octave is None else melody_octave
    melody = melody_line(song, octave, backing_octave)
    bass = None
    if left_hand == "bass":
        bass = deepcopy(prepared.bass_with_fixed_chords if fix_chords else prepared.bass)
    unit = transcription.STEPS_PER_BEAT
    if half_time:
        song, melody, bass = in_half_time(song, melody, bass)
        unit //= 2
    blocks = bass_left_hand(song, melody, bass, unit) if bass else block_chords(song, melody)

    marks = {}
    if not fix_chords:
        for s in find_suspects(song):
            marks[s.bar - 1] = f"{s.change.chord.label(song.key)}: maybe {s.suggestion.label(song.key)}?"
    if marking:
        marks[0] = marking
    tree = musicxml.build(song, melody, blocks, title, artist, marks)
    return Score(tree, song, melody, blocks, left_hand, octave, backing_octave)


def _load(events: Path, bpm: float | None) -> Song:
    try:
        return transcription.load(events, bpm)
    except (OSError, KeyError, ValueError) as error:
        raise ValueError(f"could not read {events}: {error}") from error


def _fix(suspects: list) -> None:
    for s in suspects:
        s.change.chord = s.suggestion
