"""Correct misheard notes in a riff that keeps coming back.

One bar of a busy recording is rarely clear enough to check a single note. The average of many
repeats is, because everything that differs between them fades. A note changes only when the
repeats agree that another one fits the recording better. Only instruments are checked, since a
singer never repeats a line exactly. Needs numpy.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import replace

import numpy as np

from .recording import RATE, frequency
from .transcription import STEPS_PER_BEAT, Song, clock

MIN_REPEATS = 8
SAME_RHYTHM, SAME_PITCHES, LOOSE_PITCHES = 0.75, 0.8, 0.55  # how alike two bars must be to count as repeats
OVERTONES = (3, 5, 7)  # clear of the bass, and of the overtones of the octave above
MARGIN = 0.4  # how much better another note must fit
MARGIN_IF_HEARD = 0.15  # the same, if the transcription has that note there in other repeats
FFT = 16384


def correct_riffs(song: Song, samples: np.ndarray) -> Song:
    """The song with misheard riff notes replaced, and a warning that lists them."""
    bars: dict[int, dict[int, int]] = defaultdict(dict)  # bar -> step in the bar -> pitch
    for n in song.notes:
        if n.vocal:
            continue
        bar, step = divmod(n.start, song.bar_steps)
        bars[bar].setdefault(step, n.pitch)
    used = Counter(n.pitch for n in song.notes if not n.vocal)
    changes: dict[tuple[int, int], int] = {}
    for group in _repeats(bars):
        changes.update(_check(song, samples, bars, group, [p for p, k in used.items() if k > 1]))
    if not changes:
        return song
    notes = [
        replace(n, pitch=changes[n.start, n.pitch]) if not n.vocal and (n.start, n.pitch) in changes else n
        for n in song.notes
    ]
    touched = sorted({start // song.bar_steps for start, _ in changes})
    warning = (
        f"{clock(song.bar_times[touched[0]])}: corrected {len(changes)} notes of a repeated riff "
        f"in {len(touched)} bars, by comparing its repeats with the recording."
    )
    return replace(song, notes=notes, warnings=song.warnings + [warning])


def _repeats(bars: dict[int, dict[int, int]]) -> list[list[int]]:
    """Groups of bars with nearly the same notes, largest first."""

    def likeness(a: dict[int, int], b: dict[int, int]) -> float:
        both = a.keys() & b.keys()
        if len(both) < max(3, SAME_RHYTHM * len(a.keys() | b.keys())):
            return 0.0
        return sum(a[s] == b[s] for s in both) / len(both)

    left, models = sorted(bars), []
    while left:
        near = {a: [b for b in left if likeness(bars[a], bars[b]) >= SAME_PITCHES] for a in left}
        model = max(left, key=lambda a: len(near[a]))
        if len(near[model]) < MIN_REPEATS:
            break
        models.append(model)
        left = [b for b in left if b not in near[model]]
    # A looser match is enough to join a group, but every bar joins the one it is most like.
    groups = defaultdict(list)
    for b in sorted(bars):
        closest = max(models, key=lambda m: likeness(bars[m], bars[b]), default=None)
        if closest is not None and likeness(bars[closest], bars[b]) >= LOOSE_PITCHES:
            groups[closest].append(b)
    return list(groups.values())


def _check(
    song: Song, samples: np.ndarray, bars: dict, group: list[int], pitches: list[int]
) -> dict[tuple[int, int], int]:
    """(start, written pitch) -> better pitch, for the bars of one group."""
    heard = defaultdict(Counter)
    for b in group:
        for step, pitch in bars[b].items():
            heard[step][pitch] += 1
    steps = sorted(s for s, c in heard.items() if sum(c.values()) >= len(group) / 2)
    if len(steps) < 3:
        return {}
    second = STEPS_PER_BEAT * song.bpm / 60  # sixteenths in a second
    shortest = min(b - a for a, b in zip(steps, steps[1:] + [song.bar_steps]))
    length = int((min(shortest / second, 0.25) - 0.04) * RATE)
    if length < 0.06 * RATE:
        return {}

    window = np.hanning(length)
    sound = np.zeros((len(group), len(steps), FFT // 2 + 1), np.float32)
    for i, b in enumerate(group):
        for j, step in enumerate(steps):
            begin = int((song.bar_times[b] + step / second + 0.03) * RATE)
            part = samples[max(0, begin) : max(0, begin) + length]
            if len(part) == length:
                sound[i, j] = np.log(np.abs(np.fft.rfft(part * window, FFT)) + 0.01)
    sound -= sound.mean(1, keepdims=True)  # what stands out from the rest of its bar

    middle = np.median([p for c in heard.values() for p in c.elements()])
    pitches = [p for p in pitches if abs(p - middle) <= 12 and frequency(p) * max(OVERTONES) < RATE / 2.1]
    halves = [sound[::2].mean(0), sound[1::2].mean(0)]
    whole = sound.mean(0)

    changes = {}
    in_key = song.key.scale | {song.key.leading_tone}
    for j, step in enumerate(steps):
        fit = {p: _fit(whole[j], p) for p in pitches}
        best = max(fit, key=fit.get)
        if best % 12 not in in_key:
            continue  # more likely a misreading of the recording than a correction
        for written, count in heard[step].items():
            # The octave of an overtone is uncertain, so octaves are left alone.
            if (best - written) % 12 == 0 or written not in fit:
                continue
            margin = MARGIN_IF_HEARD if heard[step][best] > 1 else MARGIN
            if fit[best] - fit[written] < margin:
                continue
            # Both halves of the repeats must agree, so that one odd bar cannot decide.
            if any(_fit(h[j], best) - _fit(h[j], written) < margin / 2 for h in halves):
                continue
            for i, b in enumerate(group):
                if bars[b].get(step) != written:
                    continue
                # An unusual note may be a real variation, so its own bar must agree too.
                if count < MIN_REPEATS and _fit(sound[i, j], best) <= _fit(sound[i, j], written):
                    continue
                changes[b * song.bar_steps + step, written] = best
    return changes


def _fit(sound: np.ndarray, pitch: int) -> float:
    """How much the overtones of a pitch stand out."""
    total = 0.0
    for harmonic in OVERTONES:
        k = frequency(pitch) * harmonic * FFT / RATE
        total += sound[int(k * 0.985) : int(k * 1.015) + 2].max()
    return total / len(OVERTONES)
