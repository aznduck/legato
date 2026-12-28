"""Reduce a transcription to a melody in the right hand and block chords in the left."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, replace
from statistics import median

from .theory import Chord
from .transcription import STEPS_PER_BEAT, ChordChange, Note, Song, clock

LOWEST_BASS = 43  # G2; lower triads sound muddy
EMERGENCY_BASS = 36  # C2; only to stay out of the way of a low melody
HIGHEST_BASS = 57  # A3
MIDDLE_C = 60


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


def melody_line(song: Song, octave: int = 0) -> list[Note]:
    """One note at a time: the vocal line, and the instrumental line where nobody sings."""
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
    if octave:
        _shift_octaves(song, line, octave)
    for n, following in zip(line, line[1:] + [None]):
        limit = following.start if following else song.n_bars * song.bar_steps
        # Hold up to the next beat, so that rests only start on a beat.
        next_beat = -(-n.end // STEPS_PER_BEAT) * STEPS_PER_BEAT
        n.end = min(limit, next_beat)
    return line


def _shift_octaves(song: Song, line: list[Note], octave: int) -> None:
    """Move the melody by whole octaves, one section at a time.

    Neighbouring sections with the same label count as one. A section stays put if moving it down would centre it below middle C, where it
    would run into the left hand. A pickup moves with the section that it leads into.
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
    for notes in groups.values():
        if octave > 0 or median(n.pitch for n in notes) + 12 * octave >= MIDDLE_C:
            for n in notes:
                n.pitch += 12 * octave


def find_suspects(song: Song) -> list[Suspect]:
    """Chords outside the key that are in the key when the same progression comes back.

    Two places match when the chords before and after have the same roots. A major chord
    that falls a fifth into the next one is left alone, since that is a normal dominant.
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
            if c.chord.fits(song.key):
                in_key.setdefault(context(i), Counter())[c.chord] += 1

    suspects = []
    for i in range(1, len(groups) - 1):
        for c in groups[i]:
            is_dominant = 4 in c.chord.intervals and (
                (groups[i + 1][0].chord.root - c.chord.root) % 12 == 5
            )
            if c.chord.fits(song.key) or is_dominant or context(i) not in in_key:
                continue
            suggestion = in_key[context(i)].most_common(1)[0][0]
            suspects.append(Suspect(c, suggestion, c.start // song.bar_steps + 1))
    return suspects


def left_hand(song: Song, melody: list[Note]) -> list[Block]:
    """Two block chords per bar, or one in bars that do not split into two halves."""
    half = song.bar_steps // 2 if song.beats_per_bar % 2 == 0 else song.bar_steps
    end = song.n_bars * song.bar_steps
    blocks = []
    previous = 47
    for start in range(0, end, half):
        stop = start + half
        chord = _main_chord(song.chords, start, stop, end)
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


def describe(song: Song, suspects: list[Suspect], fixed: bool) -> list[str]:
    lines = list(song.warnings)
    for s in suspects:
        old, new = s.change.chord.label(song.key), s.suggestion.label(song.key)
        lines.append(
            f"{clock(s.change.time)} (bar {s.bar}): {old} is outside the key, and {new} is used "
            f"when this progression repeats. " + (f"Changed to {new}." if fixed else "Left as is.")
        )
    return lines
