"""Check a transcription against the recording it came from.

This needs numpy, and ffmpeg to read the file. Bars can only be matched when the recording
keeps a fixed tempo, which holds for most produced music but not for live playing.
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
MAX_DRIFT, DRIFT_COST = 4, 0.05  # how many bars the transcription's clock may be off
LOWEST, HIGHEST = 40, 108  # MIDI range of the melody search
STRONG_LOW_END = 0.42  # the loud parts of tested songs: a ballad has 0.34, a rock song 0.48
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


def _onsets(samples: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """How much new sound starts at each moment, and the times in seconds."""
    size, hop = 1024, 220
    window = np.hanning(size).astype(np.float32)
    frames = np.lib.stride_tricks.sliding_window_view(samples, size)[::hop]
    previous, rises = None, []
    for i in range(0, len(frames), 4000):
        spectrum = np.log1p(20 * np.abs(np.fft.rfft(frames[i : i + 4000] * window, axis=1)))
        first = spectrum[:1] if previous is None else previous
        previous = spectrum[-1:]
        rises.append(np.maximum(np.diff(np.vstack([first, spectrum]), axis=0), 0).sum(1))
    rise = np.concatenate(rises)
    rise -= np.convolve(rise, np.ones(100) / 100, "same")
    return rise, np.arange(len(rise)) * hop / RATE


def find_tempo(song: Song, samples: np.ndarray) -> float | None:
    """The tempo of the recording, or None if it does not keep a fixed one."""
    rise, times = _onsets(samples)
    spans = [(b - a) for a, b in zip(song.bar_times, song.bar_times[4:]) if b > a]
    local = 4 * 60 * song.beats_per_bar / np.array(spans)
    low, high = np.percentile(local, 10) * 0.92, np.percentile(local, 90) * 1.08

    def best(part: np.ndarray, step: float) -> float:
        tempos = np.arange(low, high, step)
        score = [
            sum(
                abs((rise[part] * np.exp(-2j * np.pi * times[part] * tempo / 60 * k)).sum()) * weight
                for k, weight in ((1, 1), (2, 1), (4, 0.7))
            )
            for tempo in tempos
        ]
        return float(tempos[int(np.argmax(score))])

    overall = best(np.ones(len(times), bool), 0.02)
    # The last seconds often slow down or fade out, so they do not count.
    pieces = [best((times >= t) & (times < t + 20), 0.2) for t in np.arange(0, times[-1] - 30, 20)]
    off = sum(abs(piece / overall - 1) > 0.005 for piece in pieces)
    return overall if off <= len(pieces) * 0.2 else None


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


def _near_clock(song: Song, start: float, seconds: float, n_places: int) -> np.ndarray:
    """penalty[b, p]: the cost of placing bar b far from the time the transcription gives it.

    Its clock wanders by a few bars at most. Without this, the bars of a loop all fit the
    same place equally well, and most of them would be taken for repeats and removed.
    """
    expected = (np.array(song.bar_times[: song.n_bars]) - start) / seconds
    distance = np.abs(np.arange(n_places) - expected[:, None])
    return np.where(distance <= MAX_DRIFT, DRIFT_COST * distance, distance)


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


def align(song: Song, samples: np.ndarray) -> Song:
    """Give the score as many bars as the recording, and each bar its real time."""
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
    path = _best_path(fits - _near_clock(song, start, seconds, n_places))
    return _rebuild(song, path, fits, start, seconds)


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


def bass_line(song: Song, samples: np.ndarray) -> Bass:
    """The strongest bass note in each beat.

    Only the second half of a beat is used, since a kick drum hides the bass before that.
    """
    factor = 10
    size = len(samples) // factor
    low = np.fft.irfft(np.fft.rfft(samples)[: size // 2 + 1], size) / factor
    rate = RATE / factor
    padded = 8192
    usual = 60 / song.bpm
    beats = [(b - a) / song.beats_per_bar for a, b in zip(song.bar_times, song.bar_times[1:])]
    beats = [b if 0.8 < b / usual < 1.25 else usual for b in beats] + [usual]
    allowed = song.key.scale | {song.key.leading_tone}

    pitches: list[int | None] = []
    levels = []
    for i in range(song.n_bars * song.beats_per_bar):
        bar, beat_in_bar = divmod(i, song.beats_per_bar)
        beat = beats[bar]
        begin = song.bar_times[bar] + beat_in_bar * beat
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
    ceiling = 1.0 if _has_strong_low_end(samples) else 0.5
    levels = [min(ceiling, level / top) for level in levels]
    return Bass([p if level > 0.12 else None for p, level in zip(pitches, levels)], levels)


def lower_octave(song: Song, samples: np.ndarray) -> float | None:
    """How loud the octave below the sung melody is, compared with the melody as written.

    None if there is too little singing to tell.
    """
    ratios = []
    spare = 60 / song.bpm * song.beats_per_bar
    ends = song.bar_times[1:] + [song.bar_times[-1] + spare]
    for n in song.notes:
        length = min(n.end - n.start, 2 * STEPS_PER_BEAT)
        if not n.vocal or length < 2:
            continue
        bar, offset = divmod(n.start, song.bar_steps)
        step = (ends[bar] - song.bar_times[bar]) / song.bar_steps
        begin = song.bar_times[bar] + offset * step
        part = samples[int(max(0, begin + 0.02) * RATE) : int((begin + length * step) * RATE)]
        if len(part) < 0.07 * RATE:
            continue
        spectrum = np.abs(np.fft.rfft(part * np.hanning(len(part)), 16384))
        low, written = (
            spectrum[int(k * 0.98) : int(k * 1.02) + 2].max()
            for k in (frequency(p) * 16384 / RATE for p in (n.pitch - 12, n.pitch))
        )
        ratios.append(low / max(written, 1e-9))
    return float(np.median(ratios)) if len(ratios) >= 20 else None


def _has_strong_low_end(samples: np.ndarray) -> bool:
    """Whether drums and bass drive the loud parts, unlike in a ballad for voice and piano."""
    seconds = len(samples) // RATE
    power = np.abs(np.fft.rfft(samples[: seconds * RATE].reshape(seconds, RATE), axis=1)) ** 2
    low, everything = np.sqrt(power[:, 20:200].sum(1)), np.sqrt(power[:, 20:].sum(1))
    loud = (low > 0) & (low >= 0.65 * np.percentile(low, 95))
    return bool(loud.any()) and float(np.median(low[loud] / everything[loud])) > STRONG_LOW_END


def _chord_at(song: Song, step: int) -> Chord | None:
    active = [c for c in song.chords if c.start <= step]
    return active[-1].chord if active else None
