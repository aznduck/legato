import json
import xml.etree.ElementTree as ET

import pytest

from legato.arrange import choose_octave, find_suspects, left_hand, melody_line
from legato.cli import main
from legato.musicxml import split
from legato.theory import Chord, Key
from legato.transcription import parse


def transcription(bars, key="C:major", beat=0.5, section="verse"):
    """Build events.json data. Each bar is (length in steps, chords, notes).

    Chords are {step: label}; notes are (step, pitch, length, "V" or "I").
    """
    events, step = [], 0
    for index, (length, chords, notes) in enumerate(bars):
        for s in range(length):
            values = {}
            if s % 4 == 0:
                values["rhythm"] = {"eighth_position": s // 2}
                if step + s == 0:
                    values["rhythm"]["meter"] = [4, 4]
                    values.update(key=key, structure=section)
            if s in chords:
                values["chord"] = chords[s]
            found = [
                {"pitch": p, "track": 0 if who == "V" else 1, "duration_steps": d}
                for at, p, d, who in notes
                if at == s
            ]
            if found:
                values["melody"] = found
            if values:
                events.append(
                    {"global_subbeat": step + s, "time": (step + s) * beat / 4, "values": values}
                )
        step += length
    return {"events": events}


HELD = [(0, 72, 16, "V")]


def test_spelling_follows_the_key():
    flat, sharp = Key.parse("Bb:minor"), Key.parse("F#:major")
    assert (flat.fifths, sharp.fifths) == (-5, 6)
    assert [flat.name(pc) for pc in (10, 1, 9, 2, 11)] == ["Bb", "Db", "A", "D", "Cb"]
    assert [sharp.name(pc) for pc in (10, 8, 0, 5)] == ["A#", "G#", "B#", "E#"]
    assert sharp.spell_midi(60) == ("B", 1, 3)
    assert flat.spell_midi(59) == ("C", -1, 4)
    assert Key.parse("A#:minor") == flat


def test_chord_labels():
    assert Chord.parse("N") is None
    assert Chord.parse("F:7/5").hand_shape() == (7, 12, 16)
    assert Chord.parse("G#:maj/3").hand_shape() == (4, 7, 12)
    assert Chord.parse("A#:min7/b3").label(Key.parse("Bb:minor")) == "Bbm7/Db"
    with pytest.raises(ValueError):
        Chord.parse("nonsense")


def test_stray_beat_removed_and_short_bar_filled():
    song = parse(transcription([
        (16, {0: "C:maj"}, HELD), (12, {}, [(0, 74, 4, "V")]), (16, {}, HELD),
        (4, {}, [(0, 60, 4, "V")]), (16, {}, HELD), (16, {}, HELD),
    ]))
    assert song.n_bars == 5
    assert [n.start for n in song.notes] == [0, 16, 32, 48, 64]
    assert len(song.warnings) == 2


def test_tempo_ignores_a_fast_stretch_but_reports_it():
    data = transcription([(16, {0: "C:maj"}, HELD)] * 40)
    for e in data["events"]:  # the model's clock runs 25% fast in bars 11 to 18
        inside = min(max(e["global_subbeat"] - 160, 0), 128)
        e["time"] -= inside * 0.125 * 0.2
    song = parse(data)
    assert song.bpm == 120
    assert any("150 BPM" in w for w in song.warnings)


def test_tiny_chords_are_dropped():
    song = parse(transcription([(16, {0: "C:maj", 7: "D:min", 8: "G:maj"}, HELD)] * 2))
    assert [c.chord.root for c in song.chords] == [0, 7, 0, 7]


def test_voice_wins_and_instrument_fills_gaps():
    song = parse(transcription([
        (16, {0: "C:maj"}, [(0, 72, 8, "V"), (4, 79, 2, "I"), (8, 60, 1, "I")]),
        (16, {}, [(0, 76, 8, "I")]),
    ]))
    assert [n.pitch for n in melody_line(song)] == [72, 76]


def test_octave_shift_leaves_low_sections_alone():
    data = transcription([(16, {0: "C:maj"}, [(0, 80, 8, "V")]), (16, {}, [(0, 68, 16, "V")])])
    next(e for e in data["events"] if e["global_subbeat"] == 16)["values"]["structure"] = "chorus"
    assert [n.pitch for n in melody_line(parse(data), -1)] == [68, 68]


def test_two_chords_per_bar_below_the_melody():
    song = parse(transcription([
        (16, {0: "C:maj", 8: "F:maj", 12: "G:maj"}, [(0, 57, 16, "V")]),
        (16, {0: "N"}, HELD),
    ]))
    blocks = left_hand(song, melody_line(song))
    assert [(b.start, b.end) for b in blocks] == [(0, 8), (8, 16), (16, 32)]
    assert [b.pitches[0] % 12 for b in blocks[:2]] == [0, 5]
    assert all(b.pitches[-1] < 57 for b in blocks[:2])
    assert blocks[2].pitches == ()


def test_instrumental_bar_stays_out_of_the_bass():
    high = [(4 * i, 76, 4, "I") for i in range(4)]
    dips = [(0, 58, 8, "I"), (8, 74, 8, "I")]
    song = parse(transcription([(16, {0: "C:maj"}, high), (16, {}, dips), (16, {}, high)]))
    assert [n.pitch for n in melody_line(song, -1)] == [64] * 4 + [58, 74] + [64] * 4


def held(pitch, track="V"):
    return [(0, pitch, 16, track)]


def test_octave_depends_on_height_and_on_the_recording():
    high = parse(transcription([(16, {0: "C:maj"}, held(79)), (16, {}, held(77))]))
    low = parse(transcription([(16, {0: "C:maj"}, held(72)), (16, {}, held(71))]))
    assert choose_octave(high)[0] == -1
    assert choose_octave(high, lower_octave=1.2) == (-1, False)
    assert choose_octave(high, lower_octave=0.3)[0] == 0
    assert choose_octave(low, lower_octave=1.2) == (0, False)


def test_instrumental_section_goes_in_the_octave_of_the_voice():
    song = parse(transcription([(16, {0: "C:maj"}, held(72)), (16, {}, held(81, "I"))]))
    assert [n.pitch for n in melody_line(song)] == [72, 69]
    assert [n.pitch for n in melody_line(song, 0, 0)] == [72, 81]


def test_false_start_is_dropped_but_a_pickup_is_kept():
    first = [(0, 60, 1, "I")]
    assert parse(transcription([(8, {0: "C:maj"}, first), (16, {}, HELD), (16, {}, HELD)])).n_bars == 2
    first = [(0, 60, 4, "V"), (4, 62, 4, "V")]
    song = parse(transcription([(8, {0: "C:maj"}, first), (16, {}, HELD), (16, {}, HELD)]))
    assert (song.n_bars, song.notes[0].start) == (3, 8)


def progression(*chords):
    return transcription([(16, {0: c}, HELD) for c in chords], key="F#:major")


def test_out_of_key_chord_flagged_against_its_repeat():
    song = parse(progression("F#:maj", "G#:min", "A#:min", "F#:maj", "G#:maj", "A#:min"))
    (suspect,) = find_suspects(song)
    assert suspect.bar == 5 and suspect.suggestion.quality == "min"


def test_dominants_are_not_flagged():
    song = parse(progression("F#:maj", "G#:min", "C#:maj", "F#:maj", "G#:maj", "C#:maj"))
    assert find_suspects(song) == []


def test_split_covers_every_span_with_writable_values():
    for rest in (False, True):
        for start in range(16):
            for length in range(1, 17 - start):
                pieces = split(start, length, 16, rest)
                assert sum(size for _, size in pieces) == length
                assert all(size in (1, 2, 3, 4, 6, 8, 12, 16) for _, size in pieces)
    assert split(0, 12, 16) == [(0, 12)]
    assert split(6, 4, 16) == [(6, 2), (8, 2)]
    assert split(2, 4, 16) == [(2, 4)]


def test_command_writes_full_bars(tmp_path, capsys):
    bars = [
        (16, {0: "G#:min7", 5: "C#:7/b7", 8: "N"}, [(1, 78, 6, "V"), (9, 80, 3, "V")]),
        (16, {0: "G#:sus4(b7)"}, [(0, 77, 16, "V")]),
    ]
    source = tmp_path / "events.json"
    source.write_text(json.dumps(transcription(bars, key="F#:major")))
    main([str(source), "--title", "Test & song"])
    root = ET.parse(tmp_path / "score.musicxml").getroot()
    assert root.findtext("work/work-title") == "Test & song"
    measures = root.findall("part/measure")
    assert len(measures) == 2
    for measure in measures:
        for staff in "12":
            assert 16 == sum(
                int(n.findtext("duration"))
                for n in measure.findall("note")
                if n.findtext("staff") == staff and n.find("chord") is None
            )


def test_accidentals_are_written(tmp_path):
    first = [(0, 68, 4, "V"), (4, 68, 4, "V"), (8, 67, 4, "V"), (12, 66, 2, "V"), (14, 68, 4, "V")]
    bars = [(16, {0: "N"}, first), (16, {}, [(2, 68, 2, "V"), (4, 80, 12, "V")])]
    source = tmp_path / "events.json"
    source.write_text(json.dumps(transcription(bars, key="E:minor")))
    main([str(source), "--melody-octave", "0"])
    root = ET.parse(tmp_path / "score.musicxml").getroot()
    written = [
        (n.findtext("pitch/step") + n.findtext("pitch/octave"), n.findtext("accidental"))
        for n in root.iter("note")
        if n.find("pitch") is not None
    ]
    assert written == [
        ("G4", "sharp"), ("G4", None), ("G4", "natural"), ("F4", None), ("G4", "sharp"),
        ("G4", None), ("G4", "sharp"), ("G5", "sharp"),  # tied over the barline, then again
    ]


def test_unreadable_file_gives_a_plain_error(tmp_path, capsys):
    with pytest.raises(SystemExit):
        main([str(tmp_path / "missing.json")])
    assert "could not read" in capsys.readouterr().err
