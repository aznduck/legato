"""Command line: events.json in, MusicXML out."""

from __future__ import annotations

import argparse
from pathlib import Path

from . import musicxml, transcription
from .arrange import describe, find_suspects, left_hand, melody_line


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
    args = parser.parse_args(argv)

    try:
        song = transcription.load(args.events, args.bpm)
    except (OSError, KeyError, ValueError) as error:
        parser.exit(1, f"legato: could not read {args.events}: {error}\n")

    suspects = find_suspects(song)
    report = describe(song, suspects, args.fix_chords)
    marks: dict[int, str] = {}
    for s in suspects:
        if args.fix_chords:
            s.change.chord = s.suggestion
        else:
            marks[s.bar - 1] = f"{s.change.chord.label(song.key)}: maybe {s.suggestion.label(song.key)}?"

    melody = melody_line(song, args.melody_octave)
    tree = musicxml.build(song, melody, left_hand(song, melody), args.title, args.artist, marks)
    output = args.output or args.events.with_name("score.musicxml")
    musicxml.write(tree, output)

    print(f"Wrote {output}: {song.n_bars} bars, {song.bpm} BPM")
    if report:
        print("Worth checking:")
        for line in report:
            print(f"  {line}")
