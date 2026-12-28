"""The local web server behind the Legato page. It only answers this computer."""

from __future__ import annotations

import argparse
import json
import mimetypes
import os
import re
import signal
import sys
import tempfile
import threading
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlsplit

from .. import musicxml
from ..transcription import STEPS_PER_BEAT
from . import render
from .library import Item, Library, SheetSage, use_working_ffmpeg

STATIC = Path(__file__).parent / "static"
LARGEST_UPLOAD = 500 * 1024 * 1024
SONG = re.compile(r"/api/songs/([0-9a-f]{12})(?:/(\w+))?")


def score_data(library: Library, item: Item) -> dict:
    """Everything the page needs to show and play a score."""
    score = library.score(item, item.settings)
    song = score.song
    step = 60 / song.bpm / STEPS_PER_BEAT
    notes = [[n.start * step, (n.end - n.start) * step, [n.pitch], 1] for n in score.melody]
    notes += [[b.start * step, (b.end - b.start) * step, list(b.pitches), 0] for b in score.blocks if b.pitches]
    checks = []
    unsure = library.prepare(item).octave_unsure
    for text in song.warnings:
        if unsure and "octave was a close call" in text:
            continue  # the page says this beside the octave buttons
        bar = re.search(r"\bbar (\d+)", text)
        checks.append({"text": text, "bar": int(bar[1]) if bar else None})
    return {
        "pages": render.pages(score.tree),
        "bars": song.n_bars,
        "barSeconds": song.bar_steps * step,
        "bpm": song.bpm,
        "notes": sorted(notes),
        "checks": checks,
        "used": {"left_hand": score.left_hand, "octave": score.melody_octave},
        "octaveUnsure": unsure,
        "canHalve": song.beats_per_bar == 4,
    }


def download(library: Library, item: Item, kind: str) -> tuple[bytes, str]:
    tree = library.score(item, item.settings).tree
    if kind == "pdf":
        return render.pdf(render.pages(tree)), "application/pdf"
    with tempfile.TemporaryDirectory() as folder:
        file = Path(folder, "score.musicxml")
        musicxml.write(tree, file)
        return file.read_bytes(), "application/vnd.recordare.musicxml+xml"


class Handler(BaseHTTPRequestHandler):
    library: Library
    protocol_version = "HTTP/1.1"

    def log_message(self, *_):
        pass

    def _local(self) -> bool:
        """Refuse other websites that try to reach this server through the browser."""
        port = self.server.server_address[1]
        hosts = {f"localhost:{port}", f"127.0.0.1:{port}"}
        origin = self.headers.get("Origin")
        return self.headers.get("Host") in hosts and (
            origin is None or origin in {f"http://{h}" for h in hosts}
        )

    def _send(self, content: bytes, kind: str, status: int = 200, **headers) -> None:
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(content)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", "no-cache")
        for name, value in headers.items():
            self.send_header(name.replace("_", "-"), value)
        self.end_headers()
        self.wfile.write(content)

    def _json(self, data, status: int = 200) -> None:
        self._send(json.dumps(data).encode(), "application/json", status)

    def _fail(self, status: int, message: str) -> None:
        self.close_connection = True  # part of the request may not have been read
        self._json({"error": message}, status)

    def _length(self) -> int:
        length = int(self.headers.get("Content-Length") or 0)
        if not 0 <= length <= LARGEST_UPLOAD:
            raise ValueError("That file is too large.")
        return length

    def _handle(self) -> None:
        if not self._local():
            return self._fail(HTTPStatus.FORBIDDEN, "Only this computer can use Legato.")
        url = urlsplit(self.path)
        try:
            if url.path.startswith("/api/"):
                self._api(url.path, {k: v[0] for k, v in parse_qs(url.query).items()})
            elif self.command == "GET":
                self._static(url.path)
            else:
                self._fail(HTTPStatus.NOT_FOUND, "Not found.")
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True
        except KeyError:
            self._fail(HTTPStatus.NOT_FOUND, "That song is no longer here.")
        except ValueError as error:
            self._fail(HTTPStatus.BAD_REQUEST, str(error))
        except Exception as error:  # noqa: BLE001 - reported on the page
            print(f"Legato: {type(error).__name__}: {error}", file=sys.stderr)
            self._fail(HTTPStatus.INTERNAL_SERVER_ERROR, f"Something went wrong: {error}")

    do_GET = do_PUT = do_POST = do_PATCH = do_DELETE = _handle

    def _static(self, path: str) -> None:
        file = (STATIC / (unquote(path).lstrip("/") or "index.html")).resolve()
        if not file.is_relative_to(STATIC.resolve()) or not file.is_file():
            return self._fail(HTTPStatus.NOT_FOUND, "Not found.")
        self._send(file.read_bytes(), mimetypes.guess_type(file.name)[0] or "application/octet-stream")

    def _api(self, path: str, query: dict[str, str]) -> None:
        library, method = self.library, self.command
        if path == "/api/songs" and method == "GET":
            return self._json({"songs": library.listing(), "problem": library.sheetsage.problem()})
        if path == "/api/songs" and method == "PUT":
            item = library.add(query.get("name", ""), self._copy_body, wait="wait" in query)
            return self._json({"id": item.id})
        match = SONG.fullmatch(path)
        if not match:
            return self._fail(HTTPStatus.NOT_FOUND, "Not found.")
        item, action = library.get(match[1]), match[2]
        if method == "GET" and action in ("score", "pdf", "musicxml") and item.status != "ready":
            raise ValueError("This song is not ready yet.")
        if method == "GET" and action == "score":
            self._json(score_data(library, item))
        elif method == "GET" and action in ("pdf", "musicxml"):
            content, kind = download(library, item, action)
            name = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', " ", item.title).strip() or "Score"
            self._send(
                content, kind,
                Content_Disposition=f"attachment; filename*=UTF-8''{quote(f'{name}.{action}', safe='')}",
            )
        elif method == "PUT" and action == "events":
            library.add_events(item, self.rfile.read(self._length()))
            self._json({})
        elif method == "PATCH" and action is None:
            changes = json.loads(self.rfile.read(self._length()))
            library.update(item, changes)
            self._json({})
        elif method == "POST" and action == "retry":
            library.retry(item)
            self._json({})
        elif method == "DELETE" and action is None:
            library.delete(item)
            self._json({})
        else:
            self._fail(HTTPStatus.NOT_FOUND, "Not found.")

    def _copy_body(self, file) -> None:
        left = self._length()
        while left:
            chunk = self.rfile.read(min(left, 1 << 20))
            if not chunk:
                raise ConnectionResetError
            file.write(chunk)
            left -= len(chunk)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="legato.app", description="Open Legato in your browser.")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument(
        "--songs", type=Path, default=Path(os.environ.get("LEGATO_SONGS", "~/Legato Songs")),
        help='where songs and scores are kept (default: "Legato Songs" in your home folder)',
    )
    parser.add_argument("--no-browser", action="store_true", help="do not open the page")
    args = parser.parse_args(argv)

    use_working_ffmpeg()
    address = f"http://localhost:{args.port}/"
    try:
        # Taking the port first keeps a second copy away from the songs of the first.
        server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    except OSError:
        print(f"Legato seems to be running already. Opening {address}")
        if not args.no_browser:
            webbrowser.open(address)
        return
    library = Library(args.songs.expanduser(), SheetSage.find())
    Handler.library = library

    def stop(*_):
        raise KeyboardInterrupt

    for name in ("SIGTERM", "SIGHUP"):  # closing the Terminal window also stops SheetSage2
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), stop)
    print(f"Legato is running at {address}\nLeave this window open. Press Control-C to stop.")
    if not args.no_browser:
        threading.Timer(0.5, webbrowser.open, [address]).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nLegato stopped.")
    finally:
        library.close()
