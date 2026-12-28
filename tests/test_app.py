"""The app from upload to download, with a stand-in for SheetSage2."""

import json
import subprocess
import sys
import threading
import time
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

pytest.importorskip("verovio")
pytest.importorskip("typst")

from legato.app.library import Library, SheetSage, guess_names, read_settings
from legato.app.server import Handler
from test_legato import transcription

STAND_IN = """
import pathlib, shutil, sys, time
audio, flag, output = sys.argv[1:]
assert flag == "--output"
here = pathlib.Path(__file__).parent
while (here / "wait").exists():
    time.sleep(0.05)
if (here / "broken").exists():
    sys.exit("RuntimeError: out of memory")
target = pathlib.Path(output, "recording")
target.mkdir()
shutil.copy(here / "example.json", target / "events.json")
sys.exit(1)  # a crash after the transcription must not matter
"""


@pytest.fixture
def sheetsage(tmp_path):
    folder = tmp_path / "SheetSage2"
    folder.mkdir()
    (folder / "infer.py").write_text(STAND_IN)
    bars = [(16, {0: "C:maj", 8: "G:maj"}, [(0, 72, 8, "V"), (8, 74, 8, "V")])] * 12
    (folder / "example.json").write_text(json.dumps(transcription(bars)))
    return SheetSage(folder, Path(sys.executable))


@pytest.fixture
def app(tmp_path, sheetsage):
    library = Library(tmp_path / "songs", sheetsage)
    server = ThreadingHTTPServer(("127.0.0.1", 0), type("TestHandler", (Handler,), {"library": library}))
    threading.Thread(target=server.serve_forever, daemon=True).start()

    def call(method, path, body=None, **headers):
        connection = HTTPConnection("127.0.0.1", server.server_address[1], timeout=30)
        connection.request(method, path, body, headers)
        reply = connection.getresponse()
        content = reply.read()
        if reply.getheader("Content-Type") == "application/json":
            content = json.loads(content)
        return reply.status, content

    call.library = library
    yield call
    library.close()
    server.shutdown()
    server.server_close()


@pytest.fixture(scope="session")
def recording(tmp_path_factory):
    file = tmp_path_factory.mktemp("audio") / "song.mp3"
    subprocess.run(
        ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=523:duration=24", str(file)], check=True
    )
    return file.read_bytes()


def wait_for(app, song_id, status):
    for _ in range(400):
        song = next(s for s in app("GET", "/api/songs")[1]["songs"] if s["id"] == song_id)
        if song["status"] == status:
            return song
        time.sleep(0.05)
    raise AssertionError(song)


def test_from_recording_to_downloads(app, recording):
    status, reply = app("PUT", "/api/songs?name=Some%20One%20-%20A%20Song%20(Lyrics).mp3", recording)
    assert status == 200
    path = f"/api/songs/{reply['id']}"
    song = wait_for(app, reply["id"], "ready")
    assert (song["title"], song["artist"]) == ("A Song", "Some One")

    _, score = app("GET", f"{path}/score")
    assert score["used"]["left_hand"] == "bass"
    assert sum(page.count('class="measure') for page in score["pages"]) == score["bars"]
    assert max(start + length for start, length, *_ in score["notes"]) <= score["bars"] * score["barSeconds"] + 0.01

    settings = {"left_hand": "blocks", "octave": -1, "half_time": True}
    assert app("PATCH", path, json.dumps({"title": "New/Name", "settings": settings}))[0] == 200
    _, changed = app("GET", f"{path}/score")
    assert changed["used"] == {"left_hand": "blocks", "octave": -1}
    assert changed["bpm"] == round(score["bpm"] / 2)

    assert app("GET", f"{path}/pdf")[1].startswith(b"%PDF")
    assert b"<work-title>New/Name</work-title>" in app("GET", f"{path}/musicxml")[1]

    # The next start finds the song and its settings again.
    again = Library(app.library.folder, app.library.sheetsage)
    assert again.get(reply["id"]).settings.left_hand == "blocks"


def test_failure_is_explained_and_can_be_retried(app, sheetsage, recording):
    broken = sheetsage.folder / "broken"
    broken.touch()
    song_id = app("PUT", "/api/songs?name=a.mp3", recording)[1]["id"]
    assert "out of memory" in wait_for(app, song_id, "failed")["error"]
    assert app("GET", f"/api/songs/{song_id}/score")[0] == 400
    broken.unlink()
    app("POST", f"/api/songs/{song_id}/retry")
    wait_for(app, song_id, "ready")


def test_cancel_stops_sheetsage_and_the_queue_goes_on(app, sheetsage, recording):
    hold = sheetsage.folder / "wait"
    hold.touch()
    first = app("PUT", "/api/songs?name=a.mp3", recording)[1]["id"]
    second = app("PUT", "/api/songs?name=b.mp3", recording)[1]["id"]
    wait_for(app, first, "listening")
    while app.library.process is None:
        time.sleep(0.01)
    process = app.library.process
    assert app("DELETE", f"/api/songs/{first}")[0] == 200
    assert process.wait(timeout=5) != 0
    hold.unlink()
    wait_for(app, second, "ready")
    assert not (app.library.folder / first).exists()


def test_finished_transcription_skips_sheetsage(app, sheetsage, recording):
    events = (sheetsage.folder / "example.json").read_bytes()
    (sheetsage.folder / "infer.py").unlink()
    song_id = app("PUT", "/api/songs?name=a.mp3&wait=1", recording)[1]["id"]
    app("PUT", f"/api/songs/{song_id}/events", events)
    wait_for(app, song_id, "ready")


def test_unreadable_files_are_refused(app):
    assert app("PUT", "/api/songs?name=a.mp3", b"not audio")[0] == 400
    assert app("PUT", "/api/songs?name=a.txt", b"text")[0] == 400
    assert app("GET", "/api/songs")[1]["songs"] == []
    assert list(app.library.folder.iterdir()) == []


def test_only_this_page_can_use_the_server(app):
    assert app("GET", "/api/songs", Host="evil.example")[0] == 403
    assert app("GET", "/api/songs", Origin="http://evil.example")[0] == 403
    assert app("GET", "/../server.py")[0] == 404
    assert app("GET", "/")[0] == 200


def test_names_and_settings():
    assert guess_names("ILLIT_-_Magnetic_[Official_Audio].mp3") == ("Magnetic", "ILLIT")
    assert guess_names("song.mp3") == ("song", "")
    assert read_settings({"left_hand": "x", "octave": True, "half_time": 1}) == read_settings({})


def test_piano_sounds_are_in_the_repository():
    folder = Path(__file__).parent.parent / "legato/app/static/piano"
    names = {f"{note}{octave}.mp3" for note in ("C", "Ds", "Fs", "A") for octave in range(1, 8)}
    assert {file.name for file in folder.iterdir()} == names
    ignored = subprocess.run(["git", "check-ignore", *map(str, folder.iterdir())], cwd=folder, capture_output=True)
    assert ignored.stdout == b""
