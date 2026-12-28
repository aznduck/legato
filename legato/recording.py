"""Check a transcription against the recording it came from.

This needs numpy, and ffmpeg to read the file. It assumes a recording with a fixed
tempo, which holds for most produced music but not for live playing.
"""

from __future__ import annotations

import subprocess
from dataclasses import replace
from pathlib import Path

import numpy as np

from .arrange import Bass
from .theory import Chord
from .transcription import STEPS_PER_BEAT, ChordChange, Note, Song, clock, tidy_chords

RATE = 22050
FRAME, HOP = 4096, 441  # the hop is 20 ms
JUMP_PENALTY = 0.7  # how much better the fit must be to repeat or skip a bar
LOWEST, HIGHEST = 40, 108  # MIDI range of the melody search
BASS_NOTES = range(28, 49)  # E1 to C3


def read_audio(path: str | Path) -> np.ndarray:
    command = ["ffmpeg", "-v", "error", "-i", str(path), "-ac", "1", "-ar", str(RATE), "-f", "s16le", "-"]
    try:
        raw = subprocess.run(command, capture_output=True, check=True).stdout
    except FileNotFoundError:
        raise ValueError("ffmpeg is needed to read audio") from None
    except subprocess.CalledProcessError as error:
        raise ValueError(error.stderr.decode(errors="replace").strip()) from None
    return np.frombuffer(raw, np.int16).astype(np.float32) / 32768


def frequency(pitch: float) -> float:
    return 440 * 2 ** ((pitch - 69) / 12)


def _pitch_strength(samples: np.ndarray) -> np.ndarray:
    """How much each pitch stands out in each 20 ms frame."""
    window = np.hanning(FRAME).astype(np.float32)
    frames = np.lib.stride_tricks.sliding_window_view(samples, FRAME)[::HOP]
    bins = [round(frequency(p) * FRAME / RATE) for p in range(LOWEST, HIGHEST + 1)]
    out = np.zeros((len(frames), len(bins)), np.float32)
    for i in range(0, len(frames), 2000):
        spectrum = np.abs(np.fft.rfft(frames[i : i + 2000] * window, axis=1))
        for j, k in enumerate(bins):
            out[i : i + 2000, j] = spectrum[:, k - 1 : k + 2].max(1)
    out = np.log1p(5 * out)
    return (out - out.mean(1, keepdims=True)) / (out.std(1, keepdims=True) + 0.1)


def _bar_fits(song: Song, strength: np.ndarray, start: float, n_places: int) -> np.ndarray:
    """fits[b, p]: how well the melody of bar b matches the recording at place p."""
    step, bar = 60 / song.bpm / STEPS_PER_BEAT, song.bar_steps
    frame = lambda seconds: int((seconds - FRAME / 2 / RATE) * RATE / HOP)  # noqa: E731
    fits = np.zeros((song.n_bars, n_places))
    for n in song.notes:
        b, offset = divmod(n.start, bar)
        length = min(n.end - n.start, bar - offset)
        rows = [i for i in (n.pitch - LOWEST, n.pitch - LOWEST - 12) if 0 <= i < strength.shape[1]]
        for p in range(n_places):
            begin = start + (p * bar + offset) * step
            i = max(0, frame(begin + 0.03))
            part = strength[i : max(i + 1, frame(begin + length * step - 0.02))]
            if len(part) and rows:
                fits[b, p] += (part[:, rows] @ np.array([1, 0.5])[: len(rows)]).mean() * length / bar
    return fits - fits.mean(1, keepdims=True)


def _best_path(fits: np.ndarray) -> list[int]:
    """Place the bars in order, allowing one to repeat or skip a place at a cost."""
    n_bars, n_places = fits.shape
    best = np.full(n_places, -np.inf)
    best[0] = fits[0, 0]
    back = []
    for b in range(1, n_bars):
        options = np.full((3, n_places), -np.inf)
        options[0, 1:] = best[:-1]
        options[1] = best - JUMP_PENALTY
        options[2, 2:] = best[:-2] - JUMP_PENALTY
        choice = options.argmax(0)
        back.append(np.arange(n_places) - np.array([1, 0, 2])[choice])
        best = options.max(0) + fits[b]
    path = [int(best.argmax())]
    for pointers in reversed(back):
        path.append(int(pointers[path[-1]]))
    return path[::-1]


def align(song: Song, samples: np.ndarray) -> tuple[Song, float]:
    """Give the score as many bars as the recording.

    Returns the corrected song and the time in seconds where its first bar starts.
    """
    seconds = song.bar_steps * 60 / song.bpm / STEPS_PER_BEAT
    n_places = max(2, round(len(samples) / RATE / seconds) + 1)
    strength = _pitch_strength(samples)

    early = song.bar_times[:8]
    guess = float(np.median([t - i * seconds for i, t in enumerate(early)]))
    head = replace(song, n_bars=min(16, song.n_bars))
    head.notes = [n for n in song.notes if n.start < head.n_bars * song.bar_steps]
    start = max(
        (guess + d for d in np.arange(-0.15, 0.16, 0.05)),
        key=lambda s: np.trace(_bar_fits(head, strength, s, min(n_places, head.n_bars))),
    )
    fits = _bar_fits(song, strength, start, n_places)
    return _rebuild(song, _best_path(fits), fits, start, seconds), start


def _rebuild(song: Song, path: list[int], fits: np.ndarray, start: float, seconds: float) -> Song:
    bar = song.bar_steps
    chosen: dict[int, int] = {}  # place in the recording -> bar of the transcription
    for b, place in enumerate(path):
        if place not in chosen or fits[b, place] > fits[chosen[place], place]:
            chosen[place] = b
    n_bars = path[-1] + 1
    notes: list[Note] = []
    chords: list[ChordChange] = []
    for place in range(n_bars):
        if place not in chosen:
            # Nothing was detected here. The next bar's chord is the likeliest one.
            b = chosen[place + 1]
            active = [c for c in song.chords if c.start <= b * bar][-1:]
            chords += [ChordChange(place * bar, c.chord, start + place * seconds) for c in active]
            continue
        b, shift = chosen[place], (place - chosen[place]) * bar
        joined = chosen.get(place + 1) == b + 1
        for n in song.notes:
            if n.start // bar == b:
                end = n.end if joined else min(n.end, (b + 1) * bar)
                notes.append(replace(n, start=n.start + shift, end=end + shift))
        active = [c for c in song.chords if c.start <= b * bar][-1:]
        inside = [c for c in song.chords if b * bar < c.start < (b + 1) * bar]
        for c in active + inside:
            position = max(c.start, b * bar) + shift
            chords.append(ChordChange(position, c.chord, start + position * seconds / bar))
    sections = {}
    for b, label in song.sections:
        sections[path[min(b, len(path) - 1)]] = label

    removed = [b for b, place in enumerate(path) if chosen[place] != b]
    missing = [place for place in range(n_bars) if place not in chosen]
    warnings = [w for w in song.warnings if "check the number of bars" not in w]
    if removed:
        places = ", ".join(clock(max(0, start + path[b] * seconds)) for b in removed)
        warnings.append(f"Removed {len(removed)} bar(s) that are not in the recording, at {places}.")
    for place in missing:
        warnings.append(
            f"{clock(start + place * seconds)}: bar {place + 1} was missing. "
            "Its melody is blank, so fill it in by ear."
        )
    return replace(
        song, n_bars=n_bars, notes=notes, chords=tidy_chords(chords),
        sections=sorted(sections.items()), warnings=warnings,
        bar_times=[start + i * seconds for i in range(n_bars)],
    )


def bass_line(song: Song, samples: np.ndarray, start: float) -> Bass:
    """The strongest bass note in each beat.

    Only the second half of a beat is used, since a kick drum hides the bass before that.
    """
    factor = 10
    size = len(samples) // factor
    low = np.fft.irfft(np.fft.rfft(samples)[: size // 2 + 1], size) / factor
    rate = RATE / factor
    beat = 60 / song.bpm
    padded = 8192
    allowed = song.key.scale | {song.key.leading_tone}

    pitches: list[int | None] = []
    levels = []
    for i in range(song.n_bars * song.beats_per_bar):
        begin = start + i * beat
        whole = low[max(0, int(begin * rate)) : max(0, int((begin + beat) * rate))]
        part = low[max(0, int((begin + beat / 2) * rate)) : max(0, int((begin + beat * 1.05) * rate))]
        if len(part) < 32:
            pitches.append(None)
            levels.append(0.0)
            continue
        band = np.abs(np.fft.rfft(whole))[: int(200 * len(whole) / rate) + 1]
        levels.append(float(np.sqrt((band**2).sum()) / len(whole)))
        spectrum = np.abs(np.fft.rfft(part * np.hanning(len(part)), padded))
        chord = _chord_at(song, i * STEPS_PER_BEAT)
        scores = {}
        for p in BASS_NOTES:
            if p % 12 not in allowed:
                continue
            score = 0.0
            for harmonic, weight in ((1, 1.0), (2, 0.8), (3, 0.5)):
                k = frequency(p) * harmonic * padded / rate
                score += weight * spectrum[int(k * 0.985) : int(k * 1.02) + 2].max()
            if chord and p % 12 in chord.pitch_classes:
                score *= 1.25
            scores[p] = score
        pitches.append(max(scores, key=scores.get))
    top = float(np.percentile(levels, 95)) or 1.0
    levels = [min(1.0, level / top) for level in levels]
    return Bass([p if level > 0.12 else None for p, level in zip(pitches, levels)], levels)


def _chord_at(song: Song, step: int) -> Chord | None:
    active = [c for c in song.chords if c.start <= step]
    return active[-1].chord if active else None
