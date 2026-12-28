# Legato

Turns a song into a simple solo piano score: the melody in the right hand and two block
chords per bar in the left, or a left hand that follows the song's real bass line.

SheetSage2 does the listening. Legato reads its `events.json` and writes MusicXML, which MuseScore opens directly.

## The app

A web page that runs on your own computer: drop in a song, read the score, play it back, switch
the left hand or the melody's octave, and download a PDF or a file for MuseScore.

It expects SheetSage2 in `~/SheetSage2`, its Python environment in `~/sheetsage`, and ffmpeg 6
(`brew install ffmpeg@6`). Then:

```
git clone -b main https://github.com/aznduck/legato ~/legato
open ~/legato/"Start Legato.command"
```

After the first time, double-click `Start Legato.command` in Finder. Its window has to stay open
while you use the page. Songs are kept in the folder `Legato Songs` in your home folder.

To update, close Legato's window and run `cd ~/legato && git pull`, then start it again.

If SheetSage2 already ran on a song, drop the song and its `events.json` in together to skip that step.
Other places for SheetSage2 can be set with `LEGATO_SHEETSAGE` and `LEGATO_SHEETSAGE_PYTHON`.

The code is in `legato/app`. It draws scores with [Verovio](https://www.verovio.org) and makes PDFs
with [Typst](https://typst.app). `legato/app/static/LICENSES.md` lists the bundled sounds and fonts.

## Command line

Needs Python 3.9 or newer. From this folder:

```
python3 -m legato path/to/events.json -o "My Song.musicxml" --title "My Song"
```

| Option | What it does |
| --- | --- |
| `--bpm 150` | Sets the tempo. Without it, the tempo is measured from the recording with `--audio`, or estimated from the transcription. |
| `--melody-octave -1` | Moves the melody down an octave, except in sections that would end up in the left hand's range. `0` leaves it as transcribed. Without it, the octave is chosen automatically. |
| `--backing-octave -1` | Moves only the instrumental parts of the melody. By default they follow the vocals. |
| `--left-hand blocks` | With `--audio`, keeps plain block chords instead of the real bass (`bass`). |
| `--marking "Swung sixteenths"` | Prints a playing instruction at the start. |
| `--fix-chords` | Replaces suspicious chords (see below) instead of only marking them. |
| `--audio song.mp3` | Listens to the recording itself: corrects the number of bars, and makes the left hand follow the real bass line. Needs numpy (`pip install numpy`) and ffmpeg. |
| `--half-time` | Writes two bars as one at half the tempo. Easier to read for fast songs such as 150 BPM. |

After writing the score it lists the places worth checking by ear.

## How it decides

- **Melody:** the vocal line, with the instrumental line where nobody sings.
- **Melody octave:** SheetSage2 often writes the melody an octave too high. It moves down when it
  lies high for the right hand, unless the recording has little sound an octave below it.
  Each instrumental section goes in the octave closest to the vocals. The limits were set on
  seven songs, so check this first when a score looks too high or too low.
- **Left hand:** the chord that lasts longest in each half bar, in its plainest three-note
  form. The symbols above the staff show every chord that was detected, including quick ones.
- **Left hand with `--audio`:** the strongest low note in each beat, as long as it fits the
  chord. A new chord starts on its root. Loud sections alternate bass note and chord; quieter
  ones hold root, fifth and octave. Songs without a strong low end, such as ballads for voice
  and piano, are held throughout.
- **Number of bars with `--audio`:** each bar's melody is matched to the recording. Bars that
  were written twice are removed, and missed bars are left blank and listed.
- **Repeated riffs with `--audio`:** when an instrument repeats a bar eight times or more, the
  repeats are averaged and each note is checked against the recording. Notes that clearly fit
  another pitch are corrected and listed. Singing and octaves are left alone.
- **Rhythm:** taken from SheetSage2's beat count, not its times in seconds. The times drift
  even on songs with a fixed tempo, so the score stays at one steady tempo.
- **Bars of the wrong length:** a stray single beat is removed, and a short bar is filled up.
- **Suspicious chords:** a chord outside the key is marked when the same progression uses a
  chord inside the key elsewhere. Normal dominants are left alone.

## Limits

Only quarter-note meters (4/4, 3/4), one key and one tempo per song.
If the recording does not keep a fixed tempo, `--audio` leaves the number of bars unchecked.
Mistakes in what
SheetSage2 hears carry over into the score.

## Tests

```
pip install -e ".[dev]" -r legato/app/requirements.txt
pytest
```
