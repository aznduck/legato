"""The songs on disk, and the queue that runs SheetSage2 on them one at a time."""

from __future__ import annotations

import hashlib
import json
import os
import pickle
import queue
import re
import shutil
import signal
import subprocess
import threading
import time
import uuid
from collections import OrderedDict
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

from .. import score as scoring
from ..transcription import STEPS_PER_BEAT

PREPARED_SONGS = 6  # kept in memory, so that switching settings is quick
FFMPEG_FOLDERS = ("/opt/homebrew/opt/ffmpeg@6/bin", "/usr/local/opt/ffmpeg@6/bin")
AUDIO_TYPES = {".mp3", ".wav", ".m4a", ".flac", ".aac", ".ogg", ".aif", ".aiff"}
DIRECT_TYPES = {".mp3", ".wav"}  # given to SheetSage2 as they are; the rest are converted
CODE_VERSION = hashlib.sha256(
    b"".join(f.read_bytes() for f in sorted(Path(scoring.__file__).parent.glob("*.py")))
).hexdigest()[:12]
WORKING = ("waiting", "listening", "writing")


def use_working_ffmpeg() -> None:
    """Put Homebrew's ffmpeg 6 first on the PATH, since SheetSage2 does not work with 8."""
    for folder in FFMPEG_FOLDERS:
        if Path(folder, "ffmpeg").exists():
            os.environ["PATH"] = folder + os.pathsep + os.environ.get("PATH", "")
            return


@dataclass
class SheetSage:
    folder: Path
    python: Path

    @classmethod
    def find(cls) -> SheetSage:
        home = Path.home()
        return cls(
            Path(os.environ.get("LEGATO_SHEETSAGE", home / "SheetSage2")).expanduser(),
            Path(os.environ.get("LEGATO_SHEETSAGE_PYTHON", home / "sheetsage/bin/python")).expanduser(),
        )

    def problem(self) -> str | None:
        if not (self.folder / "infer.py").exists():
            return f"SheetSage2 was not found in {self.folder}."
        if not self.python.exists():
            return f"The Python that runs SheetSage2 was not found at {self.python}."
        if not shutil.which("ffmpeg"):
            return "ffmpeg was not found. Install it with: brew install ffmpeg@6"
        return None


@dataclass
class Settings:
    left_hand: str | None = None  # "bass", "blocks", or None for the default
    octave: int | None = None  # None picks it automatically
    half_time: bool = False


@dataclass
class Item:
    id: str
    title: str
    artist: str = ""
    audio: str = ""  # file name in the song's folder
    status: str = "waiting"  # waiting, listening, writing, ready or failed
    error: str = ""
    added: float = 0
    duration: float = 0  # of the recording, in seconds
    took: float = 0  # how long SheetSage2 needed, in seconds
    started: float = 0
    settings: Settings = field(default_factory=Settings)


def guess_names(filename: str) -> tuple[str, str]:
    """Title and artist from a file called "Artist - Title.mp3"."""
    name = re.sub(r"\s+", " ", Path(filename).stem.replace("_", " ")).strip()
    name = re.sub(
        r"\s*[(\[][^)\]]*\b(official|lyrics?|audio|video|visualizer)\b[^)\]]*[)\]]", "", name, flags=re.I
    )
    artist, dash, title = name.partition(" - ")
    if dash and artist and title:
        return title.strip(), artist.strip()
    return name or "Untitled", ""


def outline(score: scoring.Score) -> dict:
    """The notes with their times: what the page plays, and draws as a small picture."""
    song = score.song
    step = 60 / song.bpm / STEPS_PER_BEAT
    notes = [[n.start * step, (n.end - n.start) * step, [n.pitch], 1] for n in score.melody]
    notes += [[b.start * step, (b.end - b.start) * step, list(b.pitches), 0] for b in score.blocks if b.pitches]
    sections = []
    for bar, label in song.sections:
        if not sections or sections[-1][1] != label.capitalize():
            sections.append((bar, label.capitalize()))
    return {
        "bars": song.n_bars, "barSeconds": song.bar_steps * step, "notes": sorted(notes), "sections": sections,
    }


class Library:
    def __init__(self, folder: Path, sheetsage: SheetSage):
        self.folder = folder
        self.sheetsage = sheetsage
        self.items: dict[str, Item] = {}
        self.lock = threading.RLock()
        self.jobs: queue.Queue[str] = queue.Queue()
        self.process: subprocess.Popen | None = None
        self.current: str | None = None
        self.prepared: OrderedDict[str, scoring.Prepared] = OrderedDict()
        self.preparing = threading.Lock()
        folder.mkdir(parents=True, exist_ok=True)
        self._load()
        threading.Thread(target=self._work, daemon=True).start()

    # Songs on disk

    def path(self, item: Item, *parts: str) -> Path:
        return self.folder.joinpath(item.id, *parts)

    def _load(self) -> None:
        known = {f.name for f in fields(Item)}
        for file in self.folder.glob("*/song.json"):
            try:
                data = {k: v for k, v in json.loads(file.read_text()).items() if k in known}
                data["settings"] = Settings(**data.get("settings", {}))
                item = Item(**data)
            except (ValueError, TypeError):
                continue
            if item.id != file.parent.name:
                continue
            if item.status in WORKING:
                item.status = "failed"
                item.error = "Legato was closed before this song was finished."
            self.items[item.id] = item
            if item.status == "ready" and not self.path(item, "outline.json").exists():
                self.jobs.put(item.id)

    def save(self, item: Item) -> None:
        with self.lock:
            if item.id not in self.items:
                return  # deleted while it was being worked on
            temporary = self.path(item, "song.json.new")
            temporary.write_text(json.dumps(asdict(item), indent=1))
            temporary.replace(self.path(item, "song.json"))

    def get(self, song_id: str) -> Item:
        return self.items[song_id]

    def listing(self) -> list[dict]:
        with self.lock:
            items = sorted(self.items.values(), key=lambda i: -i.added)
            speeds = sorted(i.took / i.duration for i in items if i.took and i.duration)
            speed = speeds[len(speeds) // 2] if speeds else None
            out = []
            for item in items:
                entry = asdict(item)
                picture = self.path(item, "outline.json")
                entry["outline"] = picture.stat().st_mtime if picture.exists() else None
                if item.status == "listening":
                    entry["elapsed"] = time.time() - item.started
                    entry["expected"] = speed * item.duration if speed else None
                out.append(entry)
            return out

    def add(self, filename: str, write_audio, wait: bool = False) -> Item:
        """Store a recording and queue it. `write_audio` fills an open file.

        With `wait` the song is held back until its events.json is added.
        """
        suffix = Path(filename).suffix.lower()
        if suffix not in AUDIO_TYPES:
            raise ValueError("Legato can't read that kind of file. Use an MP3, WAV, M4A or FLAC.")
        title, artist = guess_names(filename)
        item = Item(uuid.uuid4().hex[:12], title, artist, "recording" + suffix, added=time.time())
        self.path(item).mkdir()
        try:
            with open(self.path(item, item.audio), "wb") as file:
                write_audio(file)
            item.duration = self._check_audio(item)
        except BaseException:
            shutil.rmtree(self.path(item), ignore_errors=True)
            raise
        with self.lock:
            self.items[item.id] = item
        self.save(item)
        if not wait:
            self.jobs.put(item.id)
        return item

    def _check_audio(self, item: Item) -> float:
        """The length in seconds. Also converts formats that SheetSage2 may not read."""
        source = self.path(item, item.audio)
        if source.suffix not in DIRECT_TYPES:
            target = source.with_suffix(".wav")
            command = ["ffmpeg", "-v", "error", "-y", "-i", str(source), "-vn", str(target)]
            if subprocess.run(command, capture_output=True, stdin=subprocess.DEVNULL).returncode:
                raise ValueError("This file could not be read as audio.")
            source.unlink()
            item.audio = target.name
            source = target
        command = ["ffprobe", "-v", "error", "-select_streams", "a:0", "-show_entries",
                   "stream=codec_type:format=duration", "-of", "json", str(source)]
        found = subprocess.run(command, capture_output=True, stdin=subprocess.DEVNULL)
        try:
            data = json.loads(found.stdout)
            if not data["streams"]:
                raise ValueError
            return float(data["format"]["duration"])
        except (ValueError, KeyError):
            raise ValueError("This file could not be read as audio.") from None

    def add_events(self, item: Item, content: bytes) -> None:
        """Use a transcription that SheetSage2 already made."""
        try:
            valid = "events" in json.loads(content)
        except (ValueError, TypeError):
            valid = False
        if not valid:
            self.delete(item)
            raise ValueError("That is not an events.json from SheetSage2.")
        self.path(item, "events.json").write_bytes(content)
        self.jobs.put(item.id)

    def update(self, item: Item, changes: dict) -> None:
        with self.lock:
            for name in ("title", "artist"):
                if isinstance(changes.get(name), str):
                    value = changes[name].strip()[:200]
                    if value or name == "artist":
                        setattr(item, name, value)
            if "settings" in changes:
                item.settings = read_settings(changes["settings"])
        self.save(item)

    def retry(self, item: Item) -> None:
        with self.lock:
            if item.status != "failed":
                return
            item.status, item.error = "waiting", ""
        self.save(item)
        self.jobs.put(item.id)

    def delete(self, item: Item) -> None:
        with self.lock:
            self.items.pop(item.id, None)
            self.prepared.pop(item.id, None)
            if self.current == item.id:
                self._stop_process()
        shutil.rmtree(self.path(item), ignore_errors=True)

    def close(self) -> None:
        with self.lock:
            self._stop_process()

    def _stop_process(self) -> None:
        if self.process and self.process.poll() is None:
            try:
                os.killpg(self.process.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass

    # The work itself

    def _work(self) -> None:
        while True:
            song_id = self.jobs.get()
            item = self.items.get(song_id)
            if not item:
                continue
            with self.lock:
                self.current = song_id
            try:
                if item.status != "ready":
                    if not self.path(item, "events.json").exists():
                        self._transcribe(item)
                    item.status = "writing"
                    self.save(item)
                self.score(item, item.settings)
                item.status = "ready"
            except Exception as error:  # noqa: BLE001 - shown to the user, and the queue goes on
                item.status, item.error = "failed", str(error) or type(error).__name__
            finally:
                with self.lock:
                    self.current = None
            self.save(item)

    def _transcribe(self, item: Item) -> None:
        problem = self.sheetsage.problem()
        if problem:
            raise RuntimeError(problem)
        output = self.path(item, "sheetsage")
        shutil.rmtree(output, ignore_errors=True)
        output.mkdir()
        audio = self.path(item, item.audio)
        command = [str(self.sheetsage.python), "infer.py", str(audio), "--output", str(output)]
        tools = str(self.sheetsage.python.parent)  # as if its environment had been activated
        environment = {**os.environ, "PATH": tools + os.pathsep + os.environ.get("PATH", "")}
        item.status, item.started = "listening", time.time()
        self.save(item)
        with open(self.path(item, "log.txt"), "wb") as log:
            with self.lock:
                if item.id not in self.items:
                    return
                self.process = subprocess.Popen(
                    command, cwd=self.sheetsage.folder, env=environment, stdin=subprocess.DEVNULL,
                    stdout=log, stderr=subprocess.STDOUT, start_new_session=True,
                )
            code = self.process.wait()
        # A crash after the transcription itself does not matter, since only this file is used.
        found = sorted(output.rglob("events.json"))
        if not found:
            lines = self.path(item, "log.txt").read_text(errors="replace").strip().splitlines()
            reason = lines[-1][:300] if lines else f"exit code {code}"
            raise RuntimeError(f"SheetSage2 stopped without a result: {reason}")
        shutil.copyfile(found[0], self.path(item, "events.json"))
        shutil.rmtree(output, ignore_errors=True)
        item.took = time.time() - item.started

    def prepare(self, item: Item) -> scoring.Prepared:
        with self.preparing:
            if item.id not in self.prepared:
                self.prepared[item.id] = self._load_prepared(item)
                while len(self.prepared) > PREPARED_SONGS:
                    self.prepared.popitem(last=False)
            self.prepared.move_to_end(item.id)
            return self.prepared[item.id]

    def _load_prepared(self, item: Item) -> scoring.Prepared:
        """Preparing takes several seconds, so the result is kept until Legato's code changes."""
        file = self.path(item, f"prepared-{CODE_VERSION}.pickle")
        try:
            return pickle.loads(file.read_bytes())
        except Exception:  # noqa: BLE001 - missing or unreadable, so make it again
            pass
        prepared = scoring.prepare(self.path(item, "events.json"), self.path(item, item.audio))
        for old in self.path(item).glob("prepared-*.pickle"):
            old.unlink()
        file.write_bytes(pickle.dumps(prepared))
        return prepared

    def score(self, item: Item, settings: Settings) -> scoring.Score:
        score = scoring.arrange(
            self.prepare(item),
            left_hand=settings.left_hand,
            melody_octave=settings.octave,
            half_time=settings.half_time,
            title=item.title,
            artist=item.artist,
        )
        if item.id in self.items:
            self.path(item, "outline.json").write_text(json.dumps(outline(score)))
        return score

    def outline(self, item: Item) -> bytes:
        """The outline of the last score made, without making it again."""
        file = self.path(item, "outline.json")
        return file.read_bytes() if file.exists() else b"null"


def read_settings(data: dict) -> Settings:
    """Settings from the page, with anything unexpected replaced by the default."""
    left_hand, octave = data.get("left_hand"), data.get("octave")
    return Settings(
        left_hand if left_hand in ("bass", "blocks") else None,
        octave if type(octave) is int and -2 <= octave <= 2 else None,
        data.get("half_time") is True,
    )
