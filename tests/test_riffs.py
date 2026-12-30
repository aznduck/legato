"""A looped riff, with a bass and noise over it, and a transcription that mishears it."""

import pytest

np = pytest.importorskip("numpy")

from legato import recording
from legato.riffs import correct_riffs
from legato.theory import Chord, Key
from legato.transcription import ChordChange, Note, Song

RIFF = [[62, 69, 70, 62, 72, 72, 69, 69], [70, 62, 69, 70, 69, 69, 65, 65]]
HEARD = [[70, 69, 70, 69, 72, 72, 69, 69], [70, 69, 69, 70, 69, 69, 65, 65]]
BARS = 24


def square(pitch, seconds):
    t = np.arange(int(seconds * recording.RATE)) / recording.RATE
    return np.sign(np.sin(2 * np.pi * recording.frequency(pitch) * t)) * np.exp(-2 * t)


def sound():
    riff = np.concatenate([square(p, 0.25) for b in range(BARS) for p in RIFF[b % 2]])
    noise = np.random.default_rng(1).normal(0, 0.05, len(riff))
    return 0.1 * riff + 0.2 * square(38, len(riff) / recording.RATE) + noise


def song(vocal=False, heard=HEARD):
    notes = [
        Note(b * 16 + 2 * k, b * 16 + 2 * k + 2, p, vocal)
        for b in range(BARS)
        for k, p in enumerate(heard[b % 2])
    ]
    notes[0].pitch = notes[128].pitch = 62  # heard correctly twice
    chords = [ChordChange(0, Chord.parse("D:min"), 0.0)]
    times = [b * 2.0 for b in range(BARS)]
    return Song(Key.parse("D:minor"), 4, 120, BARS, notes, chords, [(0, "verse")], [], times)


def test_misheard_riff_notes_are_corrected():
    fixed = correct_riffs(song(), sound())
    assert [n.pitch for n in fixed.notes] == [p for b in range(BARS) for p in RIFF[b % 2]]
    assert "corrected" in fixed.warnings[-1]


def test_right_notes_and_singing_are_left_alone():
    right = song(heard=RIFF)
    assert correct_riffs(right, sound()) is right
    sung = song(vocal=True)
    assert correct_riffs(sung, sound()) is sung


def test_a_correction_stays_in_the_key():
    played = [[62, 69, 70, 63, 72, 72, 69, 69], RIFF[1]]  # E flat, in D minor
    riff = np.concatenate([square(p, 0.25) for b in range(BARS) for p in played[b % 2]])
    heard = song(heard=RIFF)
    heard.notes[8].pitch = heard.notes[24].pitch = 63  # so E flat is a candidate
    fixed = correct_riffs(heard, 0.1 * riff)
    assert fixed.notes[3].pitch == 62


def test_loops_are_not_taken_for_extra_bars():
    # The riff is clear at first and then buried, so every bar of it fits the start best.
    buried = sound()
    later = 6 * 2 * recording.RATE
    buried[later:] += np.random.default_rng(2).normal(0, 1.5, len(buried) - later)
    assert recording.align(song(heard=RIFF), buried).n_bars == BARS
