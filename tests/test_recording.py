import numpy as np
import pytest

from legato import recording
from legato.arrange import Bass, bass_left_hand, half_time
from legato.theory import Chord, Key
from legato.transcription import ChordChange, Note, Song

BAR = 2.0  # seconds, at 120 BPM
TUNE = [(60, 64, 67, 72), (62, 65, 69, 74), (59, 62, 67, 71), (57, 60, 64, 69),
        (65, 69, 72, 77), (64, 67, 71, 76), (62, 67, 71, 74), (60, 67, 72, 76)]


def tone(pitch, seconds):
    t = np.arange(int(seconds * recording.RATE)) / recording.RATE
    f = recording.frequency(pitch)
    wave = sum(np.sin(2 * np.pi * f * h * t) / h for h in (1, 2, 3))
    return (wave * np.exp(-2 * t)).astype(np.float32)


def play(bars, bass=()):
    parts = [np.concatenate([tone(p, 0.5) for p in TUNE[b]]) for b in bars]
    sound = np.concatenate(parts) * 0.1
    for i, pitch in enumerate(bass):
        a = int(i * 0.5 * recording.RATE)
        sound[a : a + int(0.5 * recording.RATE)] += 0.4 * tone(pitch, 0.5)
    return sound


def song(bars):
    notes = [
        Note(i * 16 + 4 * k, i * 16 + 4 * k + 4, p, True)
        for i, b in enumerate(bars)
        for k, p in enumerate(TUNE[b])
    ]
    chords = [ChordChange(0, Chord.parse("C:maj"), 0.0)]
    times = [i * BAR for i in range(len(bars))]
    return Song(Key.parse("C:major"), 4, 120, len(bars), notes, chords, [(0, "verse")], [], times)


def melody_bars(result):
    out = [[] for _ in range(result.n_bars)]
    for n in result.notes:
        out[n.start // 16].append(n.pitch)
    return [tuple(b) for b in out]


@pytest.mark.parametrize(
    "written, expected",
    [
        (range(8), [TUNE[i] for i in range(8)]),
        ([0, 1, 2, 2, 3, 4, 5, 6, 7], [TUNE[i] for i in range(8)]),
        ([0, 1, 2, 4, 5, 6, 7], [*TUNE[:3], (), *TUNE[4:]]),
    ],
)
def test_bars_follow_the_recording(written, expected):
    fixed = recording.align(song(list(written)), play(range(8)))
    assert fixed.bar_times[0] == pytest.approx(0, abs=0.11)
    assert melody_bars(fixed) == expected


def test_bass_line_is_heard():
    line = [36, 36, 43, 43, 41, 41, 40, 38] * 2
    bass = recording.bass_line(song(range(4)), play(range(4), line))
    assert [p % 12 for p in bass.pitches] == [p % 12 for p in line]


def test_left_hand_follows_the_bass():
    s = song(range(2))
    quiet_then_loud = Bass([36, 36, 36, 43] * 2, [0.3] * 4 + [1.0] * 4)
    blocks = bass_left_hand(s, s.notes, quiet_then_loud, 4)
    first = [b for b in blocks if b.start < 16]
    assert [(b.start, b.end) for b in first] == [(0, 16)]  # one short fifth is ignored
    assert first[0].pitches == (36, 43, 48)
    second = [b for b in blocks if b.start >= 16]
    assert [len(b.pitches) for b in second] == [1, 3, 1, 1]  # bass, chord, bass, new bass note
    for b in second:
        assert all(b.pitches[-1] < n.pitch for n in s.notes if n.start < b.end and n.end > b.start)


def test_new_chords_start_on_the_root():
    s = song(range(1))
    s.chords.append(ChordChange(8, Chord.parse("F:maj"), 1.0))
    blocks = bass_left_hand(s, s.notes, Bass([43, 36, 36, 41], [0.3] * 4), 4)
    assert [(b.start, b.pitches[0] % 12) for b in blocks] == [(0, 0), (8, 5)]


def test_tempo_comes_from_the_recording():
    s = song(range(8))
    s.bar_times = [t * 0.93 for t in s.bar_times]  # the detected clock runs fast
    assert recording.find_tempo(s, play(list(range(8)) * 4)) == pytest.approx(120, abs=0.1)


def test_half_time_pairs_bars_and_aligns_sections():
    s = song(range(5))
    s.warnings = ["0:06: bar 4 was missing."]
    s.sections = [(0, "intro"), (1, "verse"), (3, "chorus")]
    bass = Bass([36] * 20, [1.0] * 20)
    halved, line, low = half_time(s, s.notes, bass)
    assert (halved.bpm, halved.n_bars) == (60, 3)
    assert halved.warnings == ["0:06: bar 3 was missing."]
    assert halved.sections == [(0, "intro"), (1, "verse"), (2, "chorus")]
    assert line[0].start == 8 and len(line) == 20
    assert len(low.pitches) == len(low.levels) == 24 and low.pitches[:4] == [None] * 4
