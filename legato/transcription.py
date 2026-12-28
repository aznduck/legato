"""Read SheetSage2's events.json into regular bars.

All positions are in sixteenth notes ("steps"). SheetSage2 numbers the steps of the
song itself, and those numbers are more reliable than its times in seconds: on songs
with a fixed tempo the times wander by up to several seconds while the step count
stays on the beat. So the score is built from steps, and seconds are only used to
estimate the tempo and to report where in the recording something happens.
"""

from __future__ import annotations

import json
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from statistics import median

from .theory import Chord, Key

STEPS_PER_BEAT = 4


@dataclass
class Note:
    start: int
    end: int
    pitch: int
    vocal: bool


@dataclass
class ChordChange:
    start: int
    chord: Chord | None
    time: float


@dataclass
class Song:
    key: Key
    beats_per_bar: int
    bpm: float
    n_bars: int
    notes: list[Note]
    chords: list[ChordChange]
    sections: list[tuple[int, str]]  # (bar index, label)
    warnings: list[str] = field(default_factory=list)
    bar_times: list[float] = field(default_factory=list)  # as detected, in seconds

    @property
    def bar_steps(self) -> int:
        return self.beats_per_bar * STEPS_PER_BEAT


def clock(seconds: float) -> str:
    return f"{int(seconds) // 60}:{int(seconds) % 60:02d}"


def load(path: str | Path, bpm: float | None = None) -> Song:
    return parse(json.loads(Path(path).read_text()), bpm)


def parse(data: dict, bpm: float | None = None) -> Song:
    events = data["events"]
    warnings: list[str] = []

    downbeats: list[tuple[int, float]] = []
    meters: Counter = Counter()
    meter = (4, 4)
    keys: list[tuple[int, str]] = []
    last_step = 0
    for event in events:
        step, values = event["global_subbeat"], event["values"]
        last_step = max(last_step, step)
        rhythm = values.get("rhythm")
        if rhythm:
            meter = tuple(rhythm.get("meter", meter))
            if rhythm["eighth_position"] == 0:
                downbeats.append((step, event["time"]))
                meters[meter] += 1
        if "key" in values:
            keys.append((step, values["key"]))
    if len(downbeats) < 2 or not keys:
        raise ValueError("No bars or no key found in the transcription")

    (beats, unit), _ = meters.most_common(1)[0]
    if unit != 4:
        raise ValueError(f"{beats}/{unit} time is not supported yet")
    bar_steps = beats * STEPS_PER_BEAT

    lasts: Counter = Counter()
    for (step, label), (end, _) in zip(keys, keys[1:] + [(last_step + 1, "")]):
        lasts[label] += end - step
    if len(lasts) > 1:
        warnings.append(f"The song changes key ({', '.join(lasts)}); written in one key throughout.")
    key = Key.parse(lasts.most_common(1)[0][0])

    if bpm is None:
        bpm = _tempo(downbeats)
    warnings += _clock_warnings(downbeats, bpm)

    starts, bar_times, repairs = _regular_bars(events, downbeats, last_step, bar_steps)
    warnings += repairs

    notes, chords, sections = [], [], []
    for event in events:
        step, values = event["global_subbeat"], event["values"]
        if step not in starts:
            # A section label or chord on a removed beat still applies afterwards.
            later = [s for s in starts if s > step]
            position = starts[min(later)] if later else None
        else:
            position = starts[step]
        if position is None:
            continue
        if "structure" in values:
            sections.append((position // bar_steps, values["structure"]))
        if "chord" in values:
            chords.append(ChordChange(position, Chord.parse(values["chord"]), event["time"]))
        if step in starts:
            for n in values.get("melody", []):
                notes.append(
                    Note(position, position + n["duration_steps"], n["pitch"], n["track"] == 0)
                )

    song = Song(
        key, beats, bpm, len(bar_times), notes, tidy_chords(chords), sections, warnings, bar_times
    )
    _trim_end(song)
    return song


def _tempo(downbeats: list[tuple[int, float]]) -> int:
    """Median tempo over eight-bar spans, which evens out jitter in single beats."""
    span = min(8, len(downbeats) - 1)
    return round(
        median(
            60 * (b[0] - a[0]) / STEPS_PER_BEAT / (b[1] - a[1])
            for a, b in zip(downbeats, downbeats[span:])
        )
    )


def _clock_warnings(downbeats: list[tuple[int, float]], bpm: float) -> list[str]:
    """Stretches of four or more bars whose detected tempo is over 10% off."""
    runs: list[list[int]] = []
    for i, (a, b) in enumerate(zip(downbeats, downbeats[1:])):
        local = 60 * (b[0] - a[0]) / STEPS_PER_BEAT / (b[1] - a[1])
        if abs(local / bpm - 1) > 0.1:
            if runs and i - runs[-1][1] <= 2:  # allow one good bar in between
                runs[-1][1] = i
            else:
                runs.append([i, i])
    out = []
    for first, last in runs:
        if last - first >= 3:
            (s0, t0), (s1, t1) = downbeats[first], downbeats[last + 1]
            local = 60 * (s1 - s0) / STEPS_PER_BEAT / (t1 - t0)
            out.append(
                f"{clock(t0)}-{clock(t1)}: detected at about {local:.0f} BPM instead of {bpm}. "
                f"Kept at a steady {bpm}; check the number of bars here."
            )
    return out


def _regular_bars(events, downbeats, last_step, bar_steps):
    """Give every bar the same length and map old steps to new ones.

    When SheetSage2 loses or invents a beat it writes a bar of the wrong length. A stray
    bar of one beat is removed, and a shorter bar of more than one beat is filled up.
    """
    sounding = [
        (e["global_subbeat"], n["duration_steps"])
        for e in events
        for n in e["values"].get("melody", [])
    ]
    edges = [s for s, _ in downbeats] + [last_step + 1]
    starts: dict[int, int] = {}
    warnings: list[str] = []
    bar_times: list[float] = []
    for i, (begin, end) in enumerate(zip(edges, edges[1:])):
        length, time, bar = end - begin, downbeats[i][1], len(bar_times)
        final = i == len(edges) - 2
        shift = 0
        if length < bar_steps and i == 0:
            # Less than a beat of melody before the first bar is a false start.
            if sum(d for s, d in sounding if begin <= s < end) < STEPS_PER_BEAT:
                continue
            shift = bar_steps - length  # pickup: line it up with the end of the bar
        elif length <= STEPS_PER_BEAT and not final:
            warnings.append(f"{clock(time)}: removed a stray extra beat before bar {bar + 1}.")
            continue
        elif length < bar_steps and not final:
            missing = (bar_steps - length) / STEPS_PER_BEAT
            beats = "1 beat" if missing == 1 else f"{missing:g} beats"
            warnings.append(f"{clock(time)}: bar {bar + 1} was {beats} short; filled up.")
        for step in range(begin, end):
            starts[step] = bar * bar_steps + shift + step - begin
        bar_times += [time] * max(1, -(-length // bar_steps))
    return starts, bar_times, warnings


def tidy_chords(changes: list[ChordChange]) -> list[ChordChange]:
    """Drop chords shorter than an eighth note and merge repeats of the same chord."""
    kept = [
        c
        for i, c in enumerate(changes)
        if i == len(changes) - 1 or changes[i + 1].start - c.start >= 2
    ]
    return [c for i, c in enumerate(kept) if i == 0 or c.chord != kept[i - 1].chord]


def _trim_end(song: Song) -> None:
    """Remove trailing bars with no melody, keeping one if a chord is still sounding."""
    if not song.notes:
        raise ValueError("No melody found in the transcription")
    last = (max(n.end for n in song.notes) - 1) // song.bar_steps + 1
    if last < song.n_bars:
        sounding = [c for c in song.chords if c.start <= last * song.bar_steps]
        if sounding and sounding[-1].chord:
            last += 1
    song.n_bars = min(song.n_bars, last)
    end = song.n_bars * song.bar_steps
    song.chords = [c for c in song.chords if c.start < end]
    song.sections = [s for s in song.sections if s[0] < song.n_bars]
    for n in song.notes:
        n.end = min(n.end, end)
