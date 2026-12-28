# Legato

Turns a song into a simple solo piano score: the melody in the right hand and two block
chords per bar in the left.

SheetSage2 does the listening. Legato reads its `events.json` and writes MusicXML, which MuseScore opens directly.

## Use

Needs Python 3.9 or newer and nothing else. From this folder:

```
python3 -m legato path/to/events.json -o "My Song.musicxml" --title "My Song"
```

| Option | What it does |
| --- | --- |
| `--bpm 150` | Sets the tempo. Without it, the tempo is estimated. |
| `--melody-octave -1` | Moves the melody down an octave, except in sections that would end up in the left hand's range. |
| `--fix-chords` | Replaces suspicious chords (see below) instead of only marking them. |

After writing the score it lists the places worth checking by ear.

## How it decides

- **Melody:** the vocal line, with the instrumental line where nobody sings.
- **Left hand:** the chord that lasts longest in each half bar, in its plainest three-note
  form. The symbols above the staff show every chord that was detected, including quick ones.
- **Rhythm:** taken from SheetSage2's beat count, not its times in seconds. The times drift
  even on songs with a fixed tempo, so the score stays at one steady tempo.
- **Bars of the wrong length:** a stray single beat is removed, and a short bar is filled up.
- **Suspicious chords:** a chord outside the key is marked when the same progression uses a
  chord inside the key elsewhere. Normal dominants are left alone.

## Limits

Only quarter-note meters (4/4, 3/4), one key and one tempo per song. Mistakes in what
SheetSage2 hears carry over into the score.

## Tests

```
pip install -e ".[dev]"
pytest
```
