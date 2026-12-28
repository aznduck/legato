"""Command line: events.json in, MusicXML out."""

from __future__ import annotations

import argparse
from pathlib import Path

from . import musicxml
from .score import arrange, prepare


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
        "--melody-octave", type=int, metavar="N",
        help="move the melody by N octaves, 0 to leave it as written (default: chosen for you)",
    )
    parser.add_argument(
        "--backing-octave", type=int, metavar="N",
        help="the same for the instrumental parts of the melody (default: near the vocals)",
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
    try:
        prepared = prepare(args.events, args.audio, args.bpm)
        score = arrange(
            prepared,
            left_hand=args.left_hand,
            melody_octave=args.melody_octave,
            backing_octave=args.backing_octave,
            half_time=args.half_time,
            fix_chords=args.fix_chords,
            marking=args.marking,
            title=args.title,
            artist=args.artist,
        )
    except ValueError as error:
        parser.exit(1, f"legato: {error}\n")
    output = args.output or args.events.with_name("score.musicxml")
    musicxml.write(score.tree, output)

    song = score.song
    print(f"Wrote {output}: {song.n_bars} bars, {song.bpm} BPM, melody octave {score.melody_octave}")
    if song.warnings:
        print("Worth checking:")
        for line in song.warnings:
            print(f"  {line}")
