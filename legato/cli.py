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
    parser.add_argument("--bpm", type=int, help="tempo, if you know it (default: estimated)")
    parser.add_argument(
        "--melody-octave", type=int, default=0, metavar="N",
        help="move the melody by N octaves, e.g. -1 when it is written too high",
    )
    parser.add_argument(
        "--fix-chords", action="store_true",
        help="replace out-of-key chords with the chord used when the progression repeats",
    )
    parser.add_argument(
        "--audio", type=Path, metavar="FILE",
        help="the recording: corrects the number of bars and lets the left hand follow the real bass",
    )
    parser.add_argument(
        "--half-time", action="store_true",
        help="write two bars as one at half the tempo, for fast songs",
    )
    args = parser.parse_args(argv)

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
        song, start = recording.align(song, samples)

    suspects = find_suspects(song)
    song.warnings = describe(song, suspects, args.fix_chords)
    if args.fix_chords:
        for s in suspects:
            s.change.chord = s.suggestion

    bass = recording.bass_line(song, samples, start) if args.audio else None
    melody = melody_line(song, args.melody_octave)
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
    tree = musicxml.build(song, melody, chords, args.title, args.artist, marks)
    output = args.output or args.events.with_name("score.musicxml")
    musicxml.write(tree, output)

    print(f"Wrote {output}: {song.n_bars} bars, {song.bpm} BPM")
    if song.warnings:
        print("Worth checking:")
        for line in song.warnings:
            print(f"  {line}")
