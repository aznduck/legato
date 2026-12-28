"""Pitch spelling, keys and chord labels."""

from __future__ import annotations

import re
from dataclasses import dataclass

STEPS = "FCGDAEB"  # order of the line of fifths; F is -1, C is 0
NATURAL_PC = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}

# Semitones above the root, by SheetSage2 chord quality.
QUALITIES = {
    "maj": (0, 4, 7),
    "min": (0, 3, 7),
    "dim": (0, 3, 6),
    "aug": (0, 4, 8),
    "sus2": (0, 2, 7),
    "sus4": (0, 5, 7),
    "maj6": (0, 4, 7, 9),
    "min6": (0, 3, 7, 9),
    "7": (0, 4, 7, 10),
    "maj7": (0, 4, 7, 11),
    "min7": (0, 3, 7, 10),
    "minmaj7": (0, 3, 7, 11),
    "dim7": (0, 3, 6, 9),
    "hdim7": (0, 3, 6, 10),
    "sus4(b7)": (0, 5, 7, 10),
    "9": (0, 4, 7, 10, 14),
    "maj9": (0, 4, 7, 11, 14),
    "min9": (0, 3, 7, 10, 14),
}
DEGREES = {"1": 0, "2": 2, "3": 4, "4": 5, "5": 7, "6": 9, "7": 11, "9": 14}


def _fifths(name: str) -> int:
    """Position of a note name on the line of fifths (C is 0, G is 1, F is -1)."""
    return STEPS.index(name[0]) - 1 + 7 * (name.count("#") - name.count("b"))


def pitch_class(name: str) -> int:
    return (NATURAL_PC[name[0]] + name.count("#") - name.count("b")) % 12


@dataclass(frozen=True)
class Key:
    fifths: int  # number of sharps (positive) or flats (negative)
    mode: str  # "major" or "minor"

    @classmethod
    def parse(cls, label: str) -> "Key":
        tonic, mode = label.split(":")
        mode = "minor" if mode.startswith("min") else "major"
        fifths = _fifths(tonic) - (3 if mode == "minor" else 0)
        # Prefer the spelling with fewer accidentals, such as Bb minor over A# minor.
        if fifths > 6:
            fifths -= 12
        elif fifths < -6:
            fifths += 12
        return cls(fifths, mode)

    @property
    def scale(self) -> set[int]:
        """Pitch classes of the key signature."""
        return {(7 * f) % 12 for f in range(self.fifths - 1, self.fifths + 6)}

    @property
    def leading_tone(self) -> int | None:
        """The raised seventh, which is normal in minor but not in the signature."""
        return (7 * (self.fifths + 8)) % 12 if self.mode == "minor" else None

    def spell(self, pc: int) -> tuple[str, int]:
        """The step and alteration that suit this key, e.g. 10 in Db major is (B, -1)."""
        centre = self.fifths + 2
        base = (pc * 7) % 12
        # On a tie prefer the sharper name, so minor keys get a raised leading tone.
        best = min((base + 12 * k for k in range(-3, 3)), key=lambda f: (abs(f - centre), -f))
        return STEPS[(best + 1) % 7], (best + 1) // 7

    def spell_midi(self, midi: int) -> tuple[str, int, int]:
        step, alter = self.spell(midi % 12)
        return step, alter, (midi - alter - NATURAL_PC[step]) // 12 - 1

    def name(self, pc: int) -> str:
        step, alter = self.spell(pc)
        return step + ("#" * alter if alter > 0 else "b" * -alter)


@dataclass(frozen=True)
class Chord:
    root: int  # pitch class
    quality: str
    bass: int = 0  # semitones above the root, 0 to 11

    @classmethod
    def parse(cls, label: str) -> "Chord | None":
        """Read a label such as "F:7/5". "N" (no chord) gives None."""
        if label in ("N", "X"):
            return None
        match = re.fullmatch(r"([A-G][#b]*)(?::([^/]+))?(?:/([#b]*)(\d+))?", label)
        if not match:
            raise ValueError(f"Unrecognised chord label: {label!r}")
        root, quality, accidental, degree = match.groups()
        bass = 0
        if degree:
            if degree not in DEGREES:
                raise ValueError(f"Unrecognised bass in chord label: {label!r}")
            bass = (DEGREES[degree] + accidental.count("#") - accidental.count("b")) % 12
        return cls(pitch_class(root), quality or "maj", bass)

    @property
    def intervals(self) -> tuple[int, ...]:
        if self.quality in QUALITIES:
            return QUALITIES[self.quality]
        # Unknown extension: fall back to the plain triad it is built on.
        for prefix in ("min", "dim", "aug", "sus2", "sus4"):
            if self.quality.startswith(prefix):
                return QUALITIES[prefix]
        return QUALITIES["maj"]

    @property
    def pitch_classes(self) -> set[int]:
        return {(self.root + i) % 12 for i in self.intervals}

    def fits(self, key: Key) -> bool:
        return self.pitch_classes <= key.scale | {key.leading_tone}

    def hand_shape(self) -> tuple[int, int, int]:
        """Three notes for the left hand, in semitones above the root, lowest first.

        Sixths and most sevenths become plain triads; the chord symbol keeps the detail.
        """
        third, fifth = self.intervals[1], self.intervals[2]
        shape = (0, third, 10) if self.quality in ("7", "9") else (0, third, fifth)
        if self.bass == 0:
            return shape
        if self.bass in shape:
            i = shape.index(self.bass)
            return shape[i:] + tuple(n + 12 for n in shape[:i])  # type: ignore[return-value]
        if self.bass == fifth:
            return (fifth, 12, 12 + third)
        if self.bass in (10, 11):  # seventh in the bass
            return (self.bass - 12, 0, third)
        return shape  # passing bass note: keep the chord itself

    def label(self, key: Key) -> str:
        text = key.name(self.root) + SYMBOLS.get(self.quality, (None, self.quality))[1]
        return text + (f"/{key.name((self.root + self.bass) % 12)}" if self.bass else "")


# MusicXML kind and the text shown after the root.
SYMBOLS = {
    "maj": ("major", ""),
    "min": ("minor", "m"),
    "dim": ("diminished", "dim"),
    "aug": ("augmented", "aug"),
    "sus2": ("suspended-second", "sus2"),
    "sus4": ("suspended-fourth", "sus4"),
    "maj6": ("major-sixth", "6"),
    "min6": ("minor-sixth", "m6"),
    "7": ("dominant", "7"),
    "maj7": ("major-seventh", "maj7"),
    "min7": ("minor-seventh", "m7"),
    "minmaj7": ("major-minor", "m(maj7)"),
    "dim7": ("diminished-seventh", "dim7"),
    "hdim7": ("half-diminished", "m7b5"),
    "sus4(b7)": ("suspended-fourth", "7sus4"),
    "9": ("dominant-ninth", "9"),
    "maj9": ("major-ninth", "maj9"),
    "min9": ("minor-ninth", "m9"),
}
