"""The app's web server. It only listens on this computer (127.0.0.1), and every request
needs a token that only the app's own page has, so other websites can't reach it."""
from __future__ import annotations

import json
import mimetypes
import os
import queue
import re
import secrets
import signal
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import requests

from .. import __version__, artwork, edits, waveform
from .. import config as C
from ..doctor import checkup
from ..util import file_id, log, require
from . import desktop, library, settings
from .jobs import Runner

STATIC = Path(__file__).resolve().parent / "static"
BROWSER_PLAYS = {".mp3", ".flac", ".wav", ".ogg", ".opus", ".m4a", ".mp4", ".aac"}
IDLE_EXIT = 45                 # seconds without a window before the server stops by itself
CSP = ("default-src 'self'; img-src 'self' data: blob: https://*.mzstatic.com https://*.dzcdn.net https://*.bcbits.com https://*.sndcdn.com https://*.ytimg.com https://*.scdn.co https://*.spotifycdn.com; style-src 'self' 'unsafe-inline'; "
       "media-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")


UPDATING = """<!DOCTYPE html><meta charset="utf-8"><title>DJ Track Tool</title>
<body style="margin:0;height:100vh;display:grid;place-items:center;background:#0e1013;color:#fff;font:16px Segoe UI,sans-serif"><p id="p">Updating</p>
<script>const end = Date.now() + 40000;
setInterval(async () => {
  try { if ((await (await fetch('/api/ping')).json()).started !== "%s") location.reload(); } catch {}
  if (Date.now() > end) document.getElementById('p').textContent = 'The update did not start. Close this window and open the app again.';
}, 400);</script>"""


def _code() -> dict[str, float]:
    """When each of the app's Python files was last changed."""
    return {str(f): f.stat().st_mtime for f in Path(__file__).resolve().parents[1].rglob("*.py")}


class HttpError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status

AUTO_UPDATE = 25              # up to this many songs from an older version are updated without asking (about 15 s each)


class App:
    def __init__(self, config_path=None, port: int = 8765):
        self.config_path, self.port = config_path, port
        self.token = secrets.token_urlsafe(24)
        self.started, self.code = secrets.token_hex(6), _code()
        self.runner = Runner(config_path)
        self.hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
        self._convert_lock = threading.Lock()
        self._thumb_slots = threading.Semaphore(4)

    @property
    def cfg(self):
        return C.load(self.config_path)

    def outdated(self) -> bool:
        """The app's files changed since this server started, and nothing is running that a restart would stop."""
        return not self.runner.busy and _code() != self.code

    def update_songs(self) -> None:
        """Songs analyzed by an older version are done again when the app opens. A large library is left to the button:
        that takes hours."""
        cfg = self.cfg
        waiting = {p for j in self.runner.jobs.values() if not j.finished and j.kind == "analyze" for p in j.args["paths"]}
        paths = [p for p in library.outdated(cfg) if p not in waiting and Path(p).exists()]
        if 0 < len(paths) <= AUTO_UPDATE:
            log.info("Updating %d song(s) from an older version.", len(paths))
            self.runner.add("analyze", self._update_title(paths), {"paths": paths})

    @staticmethod
    def _update_title(paths: list[str]) -> str:
        return f"Updating {len(paths):,} song{'s' if len(paths) > 1 else ''} from an older version"

    def restart(self) -> None:
        """Start again in the same process with the new files. The page waits for it."""
        time.sleep(0.4)                                  # the answer to the page goes out first
        if self.runner.busy:
            return
        log.info("The app was updated, starting again.")
        args = sys.argv[1:]
        if "ui" in args and "--no-open" not in args:
            args = [*args, "--no-open"]                  # the window is already there
        os.execv(sys.executable, [sys.executable, "-m", "djtool", *args])

    # --- reading ----------------------------------------------------------
    def _check_files(self) -> None:
        if library.check_files(self.cfg):
            self.runner.publish({"type": "library"})

    def state(self) -> dict:
        cfg = self.cfg
        rows = library.tracks(cfg)
        threading.Thread(target=self._check_files, daemon=True).start()
        return {"version": __version__, "notation": cfg["tags"]["key_notation"],
                "can_get": bool(cfg["music_dir"]),
                "jobs": [j.to_dict() for j in self.runner.jobs.values()], "tracks": rows, "keys": library.KEYS,
                "waveform_rate": waveform.RATE}

    def track(self, tid: str):
        a = library.load(self.cfg, tid)
        if not a:
            raise HttpError(404, "That track isn't in the library any more.")
        return a

    def art(self, tid: str) -> tuple[bytes, str] | None:
        """Artwork from the file itself, or the cached download. Never goes online."""
        a = self.track(tid)
        got = artwork.embedded(Path(a.path))
        if got:
            return got
        for ext, mime in ((".jpg", "image/jpeg"), (".png", "image/png")):
            f = self.cfg.library / "art" / (file_id(a.path) + ext)
            if f.exists():
                return f.read_bytes(), mime
        return None

    def thumb(self, tid: str) -> bytes:
        """Small square cover for the list, made once. Empty when there is no artwork."""
        f = library.thumb_path(self.cfg, tid)
        if not f.exists() or (not f.stat().st_size and time.time() - f.stat().st_mtime > 86400):   # "no cover" is looked at again
            with self._thumb_slots:
                art, small = self.art(tid), b""
                if art:
                    small = subprocess.run([require("ffmpeg", self.cfg["tools"].get("ffmpeg")), "-v", "error", "-i", "pipe:0",
                                            "-frames:v", "1", "-vf", "scale=96:96:force_original_aspect_ratio=increase,crop=96:96",
                                            "-q:v", "4", "-f", "mjpeg", "pipe:1"], input=art[0], capture_output=True, timeout=30).stdout
                f.parent.mkdir(parents=True, exist_ok=True)
                f.write_bytes(small)
        return f.read_bytes()

    def audio(self, tid: str) -> Path:
        """A file the browser can play. AIFF/ALAC are converted once and cached."""
        src = Path(self.track(tid).path)
        if src.suffix.lower() in BROWSER_PLAYS:
            return src
        cfg = self.cfg
        out = cfg.library / "playback" / f"{file_id(src)}-{int(src.stat().st_mtime)}.flac"
        with self._convert_lock:
            if not out.exists():
                out.parent.mkdir(parents=True, exist_ok=True)
                tmp = out.with_suffix(".tmp.flac")
                subprocess.run([require("ffmpeg", cfg["tools"].get("ffmpeg")), "-v", "error", "-y", "-i", str(src),
                                "-vn", "-compression_level", "0", str(tmp)], check=True, timeout=600,
                               stdin=subprocess.DEVNULL)
                tmp.replace(out)
        return out

    # --- actions ----------------------------------------------------------
    def _chosen(self, body: dict) -> tuple[list[str], str]:
        """The files of the tracks the page names, and a title for the job."""
        ids = [str(i) for i in body.get("tracks") or []]
        if len(ids) == 1:
            a = self.track(ids[0])
            return [a.path], a.title
        paths = library.paths_of(self.cfg, ids)
        if not paths:
            raise HttpError(404, "Those tracks aren't in the library any more.")
        return paths, f"{len(paths):,} songs"

    def change_tracks(self, action: str, body: dict) -> dict:
        """Edit, remove or delete right away: these never wait for a long analysis."""
        ids, cfg = [str(i) for i in body.get("tracks") or []][:200], self.cfg
        if not ids:
            raise HttpError(400, "Choose a song first.")
        if action == "undo":
            back = library.bring_back(cfg, ids)
            self.runner.publish({"type": "library"})
            self.runner.update_libraries(library.paths_of(cfg, back))
            return {"done": len(back)}
        if action == "edit":
            return self._edit(ids, body.get("values"), cfg)
        paths = dict(zip(ids, (library.paths_of(cfg, [i]) for i in ids)))
        paths = {i: p[0] for i, p in paths.items() if p}
        if any(self.runner.working_on(p) for p in paths.values()):
            raise HttpError(409, "This song is being worked on right now. Try again when it's done.")
        if action == "delete":
            with self.runner.files:
                desktop.recycle([p for p in paths.values() if Path(p).exists()])
            left = {i for i, p in paths.items() if Path(p).exists()}
            paths = {i: p for i, p in paths.items() if i not in left}
        else:
            left = set()
        gone = library.remove(cfg, paths)
        if gone:
            self.runner.publish({"type": "removed", "ids": gone})
            self.runner.update_libraries([paths[i] for i in gone])
        if left:
            raise HttpError(409, f"Windows didn't delete {len(left)} of {len(left) + len(gone)} files. They may be open in another program.")
        return {"done": len(gone)}

    def _edit(self, ids: list[str], values, cfg) -> dict:
        try:
            values = edits.clean(values if isinstance(values, dict) else {})
        except ValueError as e:
            raise HttpError(400, str(e)) from None
        if len(ids) > 1:
            values.pop("title", None)                    # never the same title on several songs
        if not values:
            raise HttpError(400, "Nothing was changed.")
        done, failed = [], []
        for tid in ids:
            a = library.load(cfg, tid)
            try:
                if not a:
                    raise FileNotFoundError("the file is gone")
                with self.runner.files:
                    edits.apply(a, values, cfg)
                    row = library.keep(cfg, a)
            except ValueError as e:                      # a BPM this song can't have
                if len(ids) == 1:
                    raise HttpError(400, str(e)) from None
                failed.append(f"{a.title} ({e})")
                continue
            except Exception as e:  # noqa: BLE001
                log.warning("Not changed: %s: %s", Path(a.path).name if a else tid, e)
                failed.append(f"{a.title if a else tid} ({e})")
                continue
            done.append(a.path)
            self.runner.publish({"type": "track", "track": row})
        if done:
            self.runner.update_libraries(done)
        if failed:
            raise HttpError(500, f"Couldn't change {', '.join(failed[:3])}")
        return {"done": len(done)}

    def add_job(self, body: dict) -> dict:
        kind = body.get("kind")
        if kind == "get" and isinstance(body.get("songs"), list):        # chosen from a playlist
            songs = [{k: str(s.get(k) or "")[:500] for k in ("url", "title", "artist")} for s in body["songs"][:5000] if isinstance(s, dict)]
            songs = [s for s in songs if re.match(r"https?://", s["url"])]
            if not songs:
                raise HttpError(400, "Choose at least one song.")
            return {"jobs": [self.runner.add("get", str(body.get("title") or "Playlist")[:200], {"songs": songs}).id]}
        if kind == "get":
            text = str(body.get("query", "")).strip()
            queries = [q.strip() for q in text.splitlines() if q.strip() and not q.startswith("#")]
            if not queries:
                raise HttpError(400, "Paste a link or type Artist - Title.")
            return {"jobs": [self.runner.add("get", q, {"query": q}).id for q in queries[:200]]}
        if kind == "analyze":
            if body.get("outdated"):
                paths = library.outdated(self.cfg)
                if not paths:
                    raise HttpError(400, "Every song is up to date.")
                return {"jobs": [self.runner.add("analyze", self._update_title(paths), {"paths": paths}).id]}
            if body.get("tracks"):
                paths, title = self._chosen(body)
            else:
                paths = [str(p).strip().strip('"') for p in body.get("paths", []) if str(p).strip()]
                if not paths:
                    raise HttpError(400, "Choose a folder or some files first.")
                name = re.split(r"[\\/]", paths[0].rstrip("\\/"))[-1]
                title = name if len(paths) == 1 else f"{name} and {len(paths) - 1} more"
            return {"jobs": [self.runner.add("analyze", title, {"paths": paths, "force": bool(body.get("force"))}).id]}
        if kind == "check":
            paths, title = self._chosen(body)
            return {"jobs": [self.runner.add("check", title, {"paths": paths,
                                                                "link": str(body.get("link", "")).strip()}).id]}
        if kind in ("cover", "lookup", "restore"):
            paths, title = self._chosen(body)
            return {"jobs": [self.runner.add(kind, title, {"paths": paths}).id]}
        if kind == "export":
            targets = [t for t in body.get("targets", []) if t in settings.TARGETS]
            return {"jobs": [self.runner.add("export", "DJ software export", {"targets": targets}).id]}
        if kind == "models":
            return {"jobs": [self.runner.add("models", "Genre and mood models", {}).id]}
        raise HttpError(400, "Unknown job.")


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "djtool"
    app: App

    def log_message(self, *args):                # keep the console quiet
        pass

    # --- answers ----------------------------------------------------------
    def _send(self, body: bytes, mime: str, status: int = 200, headers: dict | None = None):
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        if self.close_connection:                # say so, or the next request goes to a dead connection
            self.send_header("Connection", "close")
        for k, v in ({"Cache-Control": "no-store"} | (headers or {})).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, data, status: int = 200):
        self._send(json.dumps(data, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8", status)

    def _file(self, path: Path):
        """Send a file, with ranges so the player can jump around in it."""
        size = path.stat().st_size
        start, end, status = 0, size - 1, 200
        m = re.match(r"bytes=(\d*)-(\d*)$", self.headers.get("Range", ""))
        if m and (m.group(1) or m.group(2)):
            if m.group(1):
                start = int(m.group(1))
                end = min(size - 1, int(m.group(2))) if m.group(2) else end
            else:
                start = max(0, size - int(m.group(2)))
            if start > end:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{size}")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            status = 206
        self.send_response(status)
        self.send_header("Content-Type", mimetypes.guess_type(path.name)[0] or "application/octet-stream")
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(end - start + 1))
        self.send_header("Cache-Control", "no-store")
        if status == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.end_headers()
        if self.command == "HEAD":
            return
        with path.open("rb") as f:
            f.seek(start)
            left = end - start + 1
            while left > 0:
                chunk = f.read(min(1 << 18, left))
                if not chunk:
                    break
                self.wfile.write(chunk)
                left -= len(chunk)

    def _events(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        q = self.app.runner.listen()
        try:
            self.wfile.write(b": hello\n\n")
            while True:
                try:
                    data = f"data: {json.dumps(q.get(timeout=10), ensure_ascii=False)}\n\n"
                except queue.Empty:
                    data = ": still here\n\n"
                self.wfile.write(data.encode("utf-8"))
                self.wfile.flush()
        finally:
            self.app.runner.unlisten(q)

    # --- routing ----------------------------------------------------------
    def _handle(self):
        url = urlsplit(self.path)
        path, query = url.path, parse_qs(url.query)
        try:
            if self.headers.get("Host") not in self.app.hosts:       # stops DNS tricks
                raise HttpError(403, "Wrong address.")
            if path == "/api/ping":
                return self._json({"app": "djtool", "version": __version__, "started": self.app.started})
            if path == "/api/quit" and self.command == "POST":
                if self.headers.get("X-App-Window") != "1":      # websites can't send this header to another address
                    raise HttpError(403, "Only the app's window can do this.")
                self.server.shutdown()
                self.server.server_close()               # the address is free before the window hears back
                self.close_connection = True
                return self._json({"app": "stopped"})
            if path.startswith("/api/"):
                given = self.headers.get("X-Token") or query.get("t", [""])[0]
                if not secrets.compare_digest(given.encode(), self.app.token.encode()):
                    raise HttpError(403, "Reload the window.")
                if self.command == "POST":
                    return self._post(path)
                return self._get(path)
            if self.command == "POST":
                raise HttpError(405, "Not here.")
            return self._static(path)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            self.close_connection = True
        except HttpError as e:
            self.close_connection = self.close_connection or self.command == "POST"   # its body may be unread
            self._json({"error": str(e)}, e.status)
        except Exception as e:  # noqa: BLE001
            log.debug("request failed: %s", path, exc_info=True)
            try:
                self._json({"error": str(e)}, 500)
            except OSError:
                self.close_connection = True

    do_GET = do_HEAD = do_POST = _handle

    def _static(self, path: str):
        name = "index.html" if path == "/" else path.lstrip("/")
        f = (STATIC / name).resolve()
        if not f.is_relative_to(STATIC) or not f.is_file():
            raise HttpError(404, "Not found.")
        body = f.read_bytes()
        if name == "index.html":
            if self.app.outdated():                      # an old server with a new page shows wrong things
                threading.Thread(target=self.app.restart, daemon=True).start()
                return self._send((UPDATING % self.app.started).encode(), "text/html; charset=utf-8")
            body = body.replace(b"{{token}}", self.app.token.encode())
            return self._send(body, "text/html; charset=utf-8", headers={"Content-Security-Policy": CSP})
        mime = {".js": "text/javascript; charset=utf-8", ".css": "text/css; charset=utf-8",
                ".woff2": "font/woff2", ".svg": "image/svg+xml"}.get(f.suffix, "application/octet-stream")
        self._send(body, mime, headers={"Cache-Control": "max-age=86400" if f.suffix == ".woff2" else "no-cache"})

    def _get(self, path: str):
        app = self.app
        if path == "/api/state":
            return self._json(app.state())
        if path == "/api/events":
            return self._events()
        if path == "/api/tracks":
            return self._json(library.tracks(app.cfg))
        if path == "/api/settings":
            return self._json(settings.read(app.config_path))
        if path == "/api/doctor":
            return self._json(checkup(app.cfg, quick=True))
        m = re.match(r"^/api/jobs/(\d+)/log$", path)
        if m:
            job = app.runner.jobs.get(int(m.group(1)))
            return self._json({"lines": job.lines if job else []})
        m = re.match(r"^/api/track/([0-9a-f]{16})(?:/(waveform|audio|art|thumb))?$", path)
        if not m:
            raise HttpError(404, "Not found.")
        tid, part = m.groups()
        if part == "waveform":
            return self._send(waveform.get(Path(app.track(tid).path), app.cfg), "application/octet-stream")
        if part == "audio":
            return self._file(app.audio(tid))
        if part == "thumb":                                # the address changes when the track is analyzed again
            small = app.thumb(tid)
            return self._send(small, "image/jpeg", 200 if small else 204, headers={"Cache-Control": "max-age=604800"})
        if part == "art":
            art = app.art(tid)
            if not art:
                return self._send(b"", "text/plain", 204)      # normal, not an error
            return self._send(*art, headers={"Cache-Control": "max-age=300"})
        return self._json(library.detail(tid, app.track(tid)))

    def _post(self, path: str):
        app = self.app
        size = int(self.headers.get("Content-Length") or 0)
        if size > 3_000_000:
            self.close_connection = True
            raise HttpError(413, "Too much at once.")
        try:
            body = json.loads(self.rfile.read(size) or b"{}")
        except ValueError:
            raise HttpError(400, "Bad request.") from None
        if not isinstance(body, dict):
            raise HttpError(400, "Bad request.")
        if path == "/api/jobs":
            return self._json(app.add_job(body))
        m = re.match(r"^/api/tracks/(edit|remove|undo|delete)$", path)
        if m:
            return self._json(app.change_tracks(m.group(1), body))
        m = re.match(r"^/api/jobs/(\d+)/cancel$", path)
        if m:
            return self._json({"ok": app.runner.cancel(int(m.group(1)))})
        if path == "/api/settings":
            try:
                settings.write(body, app.config_path)
            except ValueError as e:
                raise HttpError(400, str(e)) from None
            return self._json(settings.read(app.config_path))
        if path == "/api/link":                          # is it a playlist? Then its songs, to choose from
            from .. import links
            url = links.unfold(str(body.get("url") or "")[:2000], app.cfg)
            if not re.match(r"https?://", url) or not links.is_list(url):
                return self._json({"songs": None})
            try:
                found = links.expand(url, app.cfg, bool(body.get("full")))
            except (RuntimeError, OSError, ValueError, KeyError) as e:
                raise HttpError(400, f"This list can't be read: {e}") from None
            return self._json(found)
        if path == "/api/test":
            from . import connections
            try:
                return self._json(connections.test(app.cfg, str(body.get("service")), body.get("values") if isinstance(body.get("values"), dict) else {}))
            except ValueError as e:
                raise HttpError(400, str(e)) from None
        if path == "/api/pick":
            return self._json({"paths": desktop.pick("folder" if body.get("kind") == "folder" else "files")})
        m = re.match(r"^/api/track/([0-9a-f]{16})/lookup$", path)
        if m:
            from .. import artwork, online
            a = app.track(m.group(1))
            found = online.find(app.cfg, str(body.get("artist") or a.artist)[:300], str(body.get("title") or a.title)[:300], a.duration)
            return self._json({"found": found, "cover": artwork.has_art(Path(a.path))})
        m = re.match(r"^/api/track/([0-9a-f]{16})/reveal$", path)
        if m:
            desktop.reveal(app.track(m.group(1)).path)
            return self._json({"ok": True})
        raise HttpError(404, "Not found.")


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = os.name != "nt"     # else reopening the app right after closing it fails

    def handle_error(self, request, client_address):     # a closed window isn't an error
        log.debug("connection ended", exc_info=True)


def _already_running(port: int) -> bool:
    try:
        return requests.get(f"http://127.0.0.1:{port}/api/ping", timeout=1.5).json().get("app") == "djtool"
    except (requests.RequestException, ValueError):
        return False


def _stop_when_idle(server: Server, app: App):
    last = time.monotonic() + 60                          # give the window time to open
    while True:
        time.sleep(3)
        if app.runner.listeners or app.runner.busy:
            last = time.monotonic()
        elif time.monotonic() - last > IDLE_EXIT:
            log.info("Window closed, stopping.")
            server.shutdown()
            return


def make_server(app: App) -> Server:
    handler = type("BoundHandler", (Handler,), {"app": app})
    return Server(("127.0.0.1", app.port), handler)


def serve(config_path=None, port: int = 8765, open_window: bool = True, keep_running: bool = False) -> None:
    url = f"http://127.0.0.1:{port}/"
    if _already_running(port):
        if open_window:
            desktop.open_window(url)
        return
    app = App(config_path, port)
    server = make_server(app)
    app.update_songs()
    log.info("DJ Track Tool is running at %s", url)
    if open_window:
        threading.Thread(target=desktop.open_window, args=(url,), daemon=True).start()
    if not keep_running:
        threading.Thread(target=_stop_when_idle, args=(server, app), daemon=True).start()
    if threading.current_thread() is threading.main_thread():       # ended from outside: also without leaving a file half written
        signal.signal(signal.SIGTERM, signal.default_int_handler)
    try:
        server.serve_forever(poll_interval=0.1)
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        time.sleep(0.3)                                  # the last answer goes out
        app.runner.close()
        log.info("Stopped.")
