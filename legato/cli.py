"""Command line: events.json in, MusicXML out."""

from __future__ import annotations

import argparse
from pathlib import Path

from . import musicxml, transcription
from .arrange import (
    bass_left_hand,
    describe,
    find_suspects,
    half_time,
    left_hand,
    melody_line,
)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="legato", description="Turn a SheetSage2 transcription into a simple piano score."
    )
    parser.add_argument("events", type=Path, help="events.json written by SheetSage2")
    parser.add_argument("-o", "--output", type=Path, help="score to write (default: score.musicxml beside the input)")
    parser.add_argument("--title", default="Untitled")
    parser.add_argument("--artist", default="")
    parser.add_argument("--bpm", type=float, help="tempo, if you know it (default: estimated)")
    parser.add_argument(
        "--melody-octave", type=int, default=0, metavar="N",
        help="move the melody by N octaves, e.g. -1 when it is written too high",
    )
    parser.add_argument(
        "--backing-octave", type=int, metavar="N",
        help="the same for the instrumental parts of the melody only",
    )
    parser.add_argument(
        "--left-hand", choices=("blocks", "bass"),
        help="block chords, or the real bass line (the default with --audio)",
    )
    parser.add_argument("--marking", default="", help='text above the first bar, e.g. "Swung sixteenths"')
    parser.add_argument(
        "--fix-chords", action="store_true",
        help="replace out-of-key chords with the chord used when the progression repeats",
    )
    parser.add_argument(
        "--audio", type=Path, metavar="FILE",
        help="the recording: corrects the tempo and the number of bars, and gives the real bass line",
    )
    parser.add_argument(
        "--half-time", action="store_true",
        help="write two bars as one at half the tempo, for fast songs",
    )
    args = parser.parse_args(argv)
    if args.left_hand == "bass" and not args.audio:
        parser.error("--left-hand bass needs --audio")
    if args.bpm and args.bpm == round(args.bpm):
        args.bpm = round(args.bpm)

    try:
        song = transcription.load(args.events, args.bpm)
    except (OSError, KeyError, ValueError) as error:
        parser.exit(1, f"legato: could not read {args.events}: {error}\n")

    samples = None
    if args.audio:
        try:
            from . import recording
        except ImportError:
            parser.exit(1, 'legato: --audio needs numpy. Install it with: pip install numpy\n')
        try:
            samples = recording.read_audio(args.audio)
        except ValueError as error:
            parser.exit(1, f"legato: could not read {args.audio}: {error}\n")
        tempo = args.bpm or recording.find_tempo(song, samples)
        if tempo:
            tempo = round(tempo) if abs(tempo - round(tempo)) < 0.05 else round(tempo, 1)
            song = recording.align(transcription.load(args.events, tempo), samples)
        else:
            song.warnings.append("The tempo is not fixed, so the number of bars was not checked.")

    suspects = find_suspects(song)
    song.warnings = describe(song, suspects, args.fix_chords)
    if args.fix_chords:
        for s in suspects:
            s.change.chord = s.suggestion

    bass = recording.bass_line(song, samples) if args.audio and args.left_hand != "blocks" else None
    melody = melody_line(song, args.melody_octave, args.backing_octave)
    unit = transcription.STEPS_PER_BEAT
    if args.half_time:
        try:
            song, melody, bass = half_time(song, melody, bass)
        except ValueError as error:
            parser.exit(1, f"legato: {error}\n")
        unit //= 2
    chords = bass_left_hand(song, melody, bass, unit) if bass else left_hand(song, melody)
    marks = {}
    if not args.fix_chords:
        for s in find_suspects(song):
            marks[s.bar - 1] = f"{s.change.chord.label(song.key)}: maybe {s.suggestion.label(song.key)}?"
    if args.marking:
        marks[0] = args.marking
    tree = musicxml.build(song, melody, chords, args.title, args.artist, marks)
    output = args.output or args.events.with_name("score.musicxml")
    musicxml.write(tree, output)

    print(f"Wrote {output}: {song.n_bars} bars, {song.bpm} BPM")
    if song.warnings:
        print("Worth checking:")
        for line in song.warnings:
            print(f"  {line}")
