"""One-at-a-time job queue. Runs the same functions as the command line and reports progress."""
from __future__ import annotations

import itertools
import logging
import queue
import tempfile
import threading
import time
from pathlib import Path

from .. import backends, config as C
from ..util import gentle, give_back, Cancelled, check_cancelled, file_id, iter_audio, log, on_progress, progress, read_json, write_json
from . import library

ANALYZE = ["sections", "beats", "key", "genre", "loudness", "metadata", "export"]
STAGES = {"get": ["link", "search", "download", "verify", *ANALYZE], "analyze": ANALYZE,
          "check": ["link", "verify"], "restore": ["export"], "cover": ["cover"], "lookup": ["lookup", "export"], "export": ["export"], "library": ["export"], "models": ["models"]}
SAVED = ("analyze", "get", "library")           # kinds that go on after the app was closed
KEEP = 40                     # finished jobs to remember
MAX_LINES = 400
LIBRARY_EVERY = 250           # tracks between updates of the Rekordbox/Traktor/Engine files in a long job


class Job:
    def __init__(self, jid: int, kind: str, title: str, args: dict):
        self.id, self.kind, self.title, self.args = jid, kind, title, args
        self.state = "queued"                    # queued | running | done | failed | cancelled
        self.stage = self.detail = self.error = self.note = self.file = self.path = ""
        self.eta = 0                             # seconds left, 0 = unknown
        self.index, self.total = 0, 0            # file 3 of 12
        self.lines: list[str] = []
        self.tracks: list[str] = []              # ids of tracks this job produced
        self.checks: list[dict] = []
        self.links: list[dict] = []              # shops, when a song can only be bought
        self.warnings: list[dict] = []           # downloads to look at: {song, text, url, shops, failed}
        self.created, self.started, self.finished = time.time(), 0.0, 0.0
        self.cancel = threading.Event()

    def to_dict(self) -> dict:
        d = {k: getattr(self, k) for k in ("id", "kind", "title", "state", "stage", "detail", "error", "note",
                                           "file", "eta", "index", "total", "checks", "links", "warnings", "created", "started", "finished")}
        d["stages"] = STAGES[self.kind]
        d["tracks"] = self.tracks if len(self.tracks) == 1 else []      # thousands of ids would be sent on every step
        d["last_line"] = self.lines[-1] if self.lines else ""
        return d


class _Later(Exception):
    """The job stops here and goes back into the queue."""


class _JobLog(logging.Handler):
    def __init__(self, runner: "Runner"):
        super().__init__(logging.INFO)
        self.runner = runner

    def emit(self, record):
        job = self.runner.current
        if not job or threading.current_thread() is not self.runner.thread:
            return
        line = record.getMessage().rstrip()
        if line.strip():
            job.lines = (job.lines + [line])[-MAX_LINES:]
            self.runner.publish({"type": "log", "id": job.id, "line": line})


class Runner:
    def __init__(self, config_path=None):
        self.config_path = config_path
        self.jobs: dict[int, Job] = {}
        self.current: Job | None = None
        self._ids = itertools.count(1)
        self._queue: queue.PriorityQueue = queue.PriorityQueue()      # (rank, id, job): downloads go first
        self._listeners: set[queue.Queue] = set()
        self._lock = threading.Lock()
        self.files = threading.RLock()           # held while a music file is changed, so an edit and a job never do it at once
        self.closing = False
        self._unwritten: list[str] = []          # analyzed, but not in the DJ programs' library files yet
        log.addHandler(_JobLog(self))
        self.thread = threading.Thread(target=self._loop, daemon=True, name="jobs")
        self._resume()
        self.thread.start()

    # --- surviving a restart ------------------------------------------------
    @property
    def _saved(self) -> Path:
        return C.load(self.config_path).library / "queue.json"

    def _remember(self) -> None:
        """Note the unfinished jobs, so a closed app or a restarted PC doesn't lose a long one."""
        if self.closing:                         # what is noted now goes on when the app is opened again
            return
        with self._lock:
            left = [{"kind": j.kind, "title": j.title, "args": j.args} for j in self.jobs.values()
                    if not j.finished and j.kind in SAVED]
            write_json(self._saved, left)

    def _resume(self) -> None:
        for j in read_json(self._saved) or []:
            if j.get("kind") in SAVED:
                self.add(j["kind"], j["title"], j["args"])

    # --- events -----------------------------------------------------------
    def listen(self) -> queue.Queue:
        q: queue.Queue = queue.Queue(maxsize=2000)
        with self._lock:
            self._listeners.add(q)
        return q

    def unlisten(self, q) -> None:
        with self._lock:
            self._listeners.discard(q)

    @property
    def listeners(self) -> int:
        return len(self._listeners)

    def publish(self, event: dict) -> None:
        with self._lock:
            for q in list(self._listeners):
                try:
                    q.put_nowait(event)
                except queue.Full:
                    pass

    def _changed(self, job: Job) -> None:
        self.publish({"type": "job", "job": job.to_dict()})

    # --- control ----------------------------------------------------------
    def add(self, kind: str, title: str, args: dict) -> Job:
        job = Job(next(self._ids), kind, title, args)
        with self._lock:
            self.jobs[job.id] = job
            finished = [j.id for j in self.jobs.values() if j.finished]
            for old in finished[:-KEEP]:
                del self.jobs[old]
        self._remember()
        self._changed(job)
        self._put(job)
        return job

    def update_libraries(self, paths: list[str]) -> None:
        """Have the DJ programs' library files written again after songs were edited or removed."""
        with self._lock:
            waiting = next((j for j in self.jobs.values() if j.kind == "library" and j.state == "queued"), None)
            if waiting:
                waiting.args["paths"] += paths
        if waiting:
            self._remember()
        else:
            self.add("library", "DJ library files", {"paths": list(paths)})

    def working_on(self, path: str) -> bool:
        return self.current is not None and path in (self.current.path, *(
            self.current.args.get("paths", []) if self.current.kind in ("cover", "lookup", "restore", "check") else []))

    def cancel(self, jid: int) -> bool:
        job = self.jobs.get(jid)
        if not job or job.finished:
            return False
        job.cancel.set()
        if job.state == "queued":
            job.state, job.finished = "cancelled", time.time()
            self._remember()
        self._changed(job)
        return True

    def close(self, wait: float = 120) -> None:
        """Stop for good. The file being worked on is never left half written; unfinished jobs go on next time."""
        self.closing = True
        job = self.current
        if job:
            job.cancel.set()
        end = time.monotonic() + wait
        while self.current is not None and time.monotonic() < end:
            time.sleep(0.05)

    def _put(self, job: Job) -> None:
        self._queue.put((job.kind != "get", job.id, job))

    def _download_waits(self) -> bool:
        with self._lock:
            return any(j.kind == "get" and j.state == "queued" for j in self.jobs.values())

    @property
    def busy(self) -> bool:
        return self.current is not None or not self._queue.empty()

    # --- work -------------------------------------------------------------
    def _loop(self) -> None:
        while True:
            job = self._queue.get()[2]
            if self.closing:
                return
            if job.cancel.is_set():
                continue
            self.current = job
            if self.closing:                     # closed at this very moment
                job.cancel.set()
            job.state, job.started = "running", time.time()
            gentle(C.load(self.config_path)["analysis"]["load"] != "full")
            self._changed(job)

            def step(stage, detail="", job=job):
                job.stage, job.detail = stage, detail
                self._changed(job)
            # the page's own requests run on other threads; only this one may be stopped
            on_progress(step, lambda job=job: job.cancel.is_set() and threading.current_thread() is self.thread)
            try:
                getattr(self, f"_do_{job.kind}")(job, C.load(self.config_path))
                job.state = "failed" if job.error else "done"
            except _Later:
                job.state = "queued"
            except Cancelled:
                job.state = "cancelled"
            except Exception as e:  # noqa: BLE001
                log.exception("Job failed") if log.level <= logging.DEBUG else log.error("%s", e)
                job.state, job.error = "failed", str(e)
            finally:
                on_progress(step)                # from here on it can't be stopped halfway
                try:
                    if self._queue.empty() or self.closing:      # with more jobs waiting, the last one writes them all
                        self._write_libraries()
                        backends.sections.close()        # gives the graphics card and the PC their memory back
                        backends.listener.close()
                        give_back()
                    library.save(C.load(self.config_path))
                except Exception as e:  # noqa: BLE001
                    job.state, job.error = "failed", str(e)
                    log.error("Writing the DJ library files failed: %s", e)
                on_progress(None)
                if job.state == "queued":                # goes on after the download
                    self._put(job)
                else:
                    job.finished = time.time()
                self.current = None
                self._remember()
                self._changed(job)

    def _write_libraries(self) -> None:
        """Bring the Rekordbox, Traktor and Engine files up to date with what was analyzed since last time."""
        if not self._unwritten:
            return
        from ..analysis import load_stored
        from ..cli import export_libraries
        cfg, paths = C.load(self.config_path), self._unwritten
        progress("export")
        fresh = [load_stored(cfg, Path(p)) for p in paths] if "engine" in cfg["export"]["targets"] else []
        export_libraries([a for a in fresh if a], cfg, cfg["export"]["targets"])
        self._unwritten = []

    def _finish_track(self, job: Job, a, cfg) -> None:
        """Tags go into the file right away: stopping a long job never loses finished tracks."""
        from .. import waveform
        from ..cli import export_file
        progress("export")
        with self.files:
            export_file(a, cfg, cfg["export"]["targets"])
        try:
            waveform.get(Path(a.path), cfg)      # ready before the track is opened
        except Exception as e:  # noqa: BLE001
            log.debug("waveform: %s", e)
        self._unwritten.append(a.path)
        row = library.add(cfg, a)
        job.tracks.append(row["id"])
        self.publish({"type": "track", "track": row})

    def _do_get(self, job: Job, cfg) -> None:
        """One link, or the songs chosen from a playlist. In a playlist one song that fails never stops the others."""
        from ..analysis import load_stored
        from ..pipeline import NotLossless, fetch
        songs = job.args.get("songs") or [{"url": job.args["query"]}]
        many, begin, ready, lossless = "songs" in job.args, time.monotonic(), 0, 0
        job.warnings, first = list(job.args.get("warnings", [])), job.args.get("done", 0)
        job.total = len(songs)
        for i, song in enumerate(songs[first:], first + 1):
            check_cancelled()
            name = " - ".join(x for x in (song.get("artist"), song.get("title")) if x) or song["url"]
            job.index, job.file = i, name if many else ""
            job.eta = int((time.monotonic() - begin) / (i - first - 1) * (len(songs) - i + 1)) if i > first + 1 else 0
            self._changed(job)
            warn, shops, failed = [], [], False
            try:
                got = fetch(song["url"], cfg)
                a = load_stored(cfg, got.path)
                self._finish_track(job, a, cfg)
                name = f"{a.artist} - {a.title}" if a.artist else a.title
                warn, shops, ready, lossless = got.warnings, got.shops, ready + 1, lossless + got.lossless
            except NotLossless as e:
                warn, shops, failed = [str(e)], e.shops, True
            except Exception as e:  # noqa: BLE001
                log.error("Failed: %s: %s", name, e)
                warn, failed = [f"Not downloaded: {e}"], True
            if warn:
                url = song["url"] if song["url"].startswith("http") else ""
                job.warnings.append({"song": name, "text": " ".join(warn), "url": url, "shops": shops, "failed": failed})
            job.args.update(done=i, warnings=job.warnings)       # a closed app goes on with the next song
            if many:
                self._remember()
            else:
                job.title = name
            if len(self._unwritten) >= LIBRARY_EVERY:
                self._write_libraries()
        lost = sum(w["failed"] for w in job.warnings)
        if not many:
            job.error, job.note = (job.warnings[0]["text"], "") if lost else ("", job.warnings[0]["text"] if job.warnings else "")
            return
        job.note = f"{ready:,} of {len(songs) - first:,} downloaded, {lossless:,} of them lossless." + (
            f" {len(job.warnings):,} to look at." if job.warnings else "")
        if lost and lost == len(songs):
            job.error = "None of the songs could be downloaded."

    def _do_analyze(self, job: Job, cfg) -> None:
        from ..analysis import analyze
        files = list(iter_audio(job.args["paths"]))
        if not files:
            job.error = "No audio files found there."
            return
        force, known = bool(job.args.get("force")), library.analyzed(cfg)
        todo = files if force else [f for f in files if file_id(f) not in known]
        skipped = len(files) - len(todo)
        if skipped:
            job.note = f"{skipped:,} of {len(files):,} files were analyzed before and were skipped." if todo else \
                "Already analyzed." if skipped == 1 else f"All {skipped:,} files were analyzed before."
            log.info("%s", job.note)
        job.total, begin, failed = len(todo), time.monotonic(), []
        for i, f in enumerate(todo, 1):
            check_cancelled()
            if i > 1 and self._download_waits():         # a long analysis makes room for a download between two songs
                job.args["paths"] = [str(p) for p in todo[i - 1:]]
                raise _Later
            job.index, job.file, job.path = i, f.name, str(f)
            job.eta = int((time.monotonic() - begin) / (i - 1) * (len(todo) - i + 1)) if i > 1 else 0
            self._changed(job)
            log.info("=== %s", f.name)
            try:
                self._finish_track(job, analyze(f, cfg, force=force), cfg)
            except Exception as e:  # noqa: BLE001
                log.error("Failed: %s: %s", f.name, e)
                failed.append(f.name)
            if len(self._unwritten) >= LIBRARY_EVERY:
                self._write_libraries()
        if failed:
            job.error = (f"{len(failed):,} of {len(todo):,} files failed: " if len(todo) > 1 else "Failed: ") \
                + ", ".join(failed[:3]) + ("..." if len(failed) > 3 else "")

    def _do_check(self, job: Job, cfg) -> None:
        from ..resolve import download_reference_audio, resolve
        from ..util import progress
        from ..verify import verify
        ref = None
        if job.args.get("link"):
            progress("link")
            ref = resolve(job.args["link"], cfg)
        with tempfile.TemporaryDirectory() as tmp:
            audio = download_reference_audio(ref, Path(tmp), cfg) if ref else None
            for f in iter_audio(job.args["paths"]):
                progress("verify", f.name)
                rep = verify(f, ref, cfg, audio, allow_extended=True)
                # without a link there is nothing to compare identity with
                job.checks = [c for c in rep.to_dict()["checks"] if ref or c["name"] in ("decode", "spectrum")]
                if not rep.ok:
                    job.error = "This file has a problem: " + next(c.detail for c in rep.checks if c.status == "fail")
                self._keep_quality(f, cfg)

    def _keep_quality(self, path: Path, cfg) -> None:
        """The check also updates the song list."""
        from ..analysis import load_stored
        from ..probe import probe
        from ..verify import quality
        a = load_stored(cfg, path)
        if a:
            a.quality = quality(path, probe(path, cfg), cfg)
            self.publish({"type": "track", "track": library.keep(cfg, a)})

    def _do_cover(self, job: Job, cfg) -> None:
        """Look for a cover now, for one song."""
        from .. import artwork, originals
        progress("cover")
        for p in map(Path, job.args["paths"]):
            a = library.load(cfg, file_id(p))
            if artwork.has_art(p):
                job.note = "This song already has a cover."
            elif a and (got := artwork.fetch(a, cfg)):
                with self.files:
                    originals.keep(p, cfg)
                    artwork.put(p, got[0], got[1])
                job.note = "Cover added."
            else:
                job.error = "No cover found for this artist and title. Check that both are spelled right."
            library.thumb_path(cfg, file_id(p)).unlink(missing_ok=True)
            self.publish({"type": "cover", "id": file_id(p)})

    def _do_lookup(self, job: Job, cfg) -> None:
        """Fill in what's missing from the music databases. What a song already has stays."""
        from .. import artwork, edits, online, originals
        paths, changed, unknown = job.args["paths"], 0, []
        job.total, begin = len(paths), time.monotonic()
        for i, p in enumerate(map(Path, paths), 1):
            check_cancelled()
            job.index, job.file = i, p.name
            job.eta = int((time.monotonic() - begin) / (i - 1) * (len(paths) - i + 1)) if i > 1 else 0
            self._changed(job)
            progress("lookup")
            a = library.load(cfg, file_id(p))
            found = online.find(cfg, a.artist, a.title, a.duration) if a and p.exists() else {}
            if not found:
                unknown.append(p.name)
                continue
            a.db_tags["online"] = found
            values = edits.missing(a, found)
            with self.files:
                a = library.load(cfg, file_id(p)) or a          # it may have been edited during the lookup
                a.db_tags["online"] = found
                values = {k: v for k, v in values.items() if k in edits.missing(a, found)}
                if values:
                    edits.apply(a, values, cfg)
                art = not artwork.has_art(p) and artwork.fetch(a, cfg)
                if art:
                    originals.keep(p, cfg)
                    artwork.put(p, art[0], art[1])
                row = library.keep(cfg, a)
            changed += bool(values or art)
            self.publish({"type": "track", "track": row})
            if art:
                library.thumb_path(cfg, file_id(p)).unlink(missing_ok=True)
                self.publish({"type": "cover", "id": file_id(p)})
            if values:
                self._unwritten.append(str(p))
        job.note = f"Info added to {changed:,} of {len(paths):,} songs." + (f" {len(unknown):,} not found: {', '.join(unknown[:3])}" if unknown else "")

    def _do_restore(self, job: Job, cfg) -> None:
        from .. import edits, originals
        from ..analysis import load_stored
        for p in job.args["paths"]:
            with self.files:
                done = originals.restore(Path(p), cfg)
            if done:
                a = load_stored(cfg, Path(p))
                if a and edits.undo(a):
                    self.publish({"type": "track", "track": library.keep(cfg, a)})
                    self._unwritten.append(p)
                job.note = "The tags, comment and cue points from before are back in the file."
            else:
                job.error = "There is no saved copy of this song's original tags."

    def _do_library(self, job: Job, cfg) -> None:
        self._unwritten += job.args["paths"]             # written when no more jobs are waiting

    def _do_export(self, job: Job, cfg) -> None:
        from ..analysis import all_stored
        from ..cli import export
        export(all_stored(cfg), cfg, job.args.get("targets") or cfg["export"]["targets"])
        self._unwritten = []

    def _do_models(self, job: Job, cfg) -> None:
        import argparse

        from ..cli import cmd_models
        from ..util import progress
        progress("models")
        cmd_models(argparse.Namespace(force=False), cfg)
