"""One-at-a-time job queue. Runs the same functions as the command line and reports progress."""
from __future__ import annotations

import itertools
import logging
import queue
import tempfile
import threading
import time
from pathlib import Path

from .. import config as C
from ..util import Cancelled, check_cancelled, iter_audio, log, on_progress

ANALYZE = ["sections", "beats", "key", "genre", "loudness", "metadata", "export"]
STAGES = {"get": ["link", "search", "download", "verify", *ANALYZE], "analyze": ANALYZE,
          "check": ["link", "verify"], "export": ["export"], "models": ["models"]}
KEEP = 40                     # finished jobs to remember
MAX_LINES = 400


class Job:
    def __init__(self, jid: int, kind: str, title: str, args: dict):
        self.id, self.kind, self.title, self.args = jid, kind, title, args
        self.state = "queued"                    # queued | running | done | failed | cancelled
        self.stage = self.detail = self.error = ""
        self.index, self.total = 0, 0            # file 3 of 12
        self.lines: list[str] = []
        self.tracks: list[str] = []              # ids of tracks this job produced
        self.checks: list[dict] = []
        self.created, self.started, self.finished = time.time(), 0.0, 0.0
        self.cancel = threading.Event()

    def to_dict(self) -> dict:
        d = {k: getattr(self, k) for k in ("id", "kind", "title", "state", "stage", "detail", "error", "index",
                                           "total", "tracks", "checks", "created", "started", "finished")}
        d["stages"] = STAGES[self.kind]
        d["last_line"] = self.lines[-1] if self.lines else ""
        return d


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
        self._queue: queue.Queue[Job] = queue.Queue()
        self._listeners: set[queue.Queue] = set()
        self._lock = threading.Lock()
        log.addHandler(_JobLog(self))
        self.thread = threading.Thread(target=self._loop, daemon=True, name="jobs")
        self.thread.start()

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
        self._changed(job)
        self._queue.put(job)
        return job

    def cancel(self, jid: int) -> bool:
        job = self.jobs.get(jid)
        if not job or job.finished:
            return False
        job.cancel.set()
        if job.state == "queued":
            job.state, job.finished = "cancelled", time.time()
        self._changed(job)
        return True

    @property
    def busy(self) -> bool:
        return self.current is not None or not self._queue.empty()

    # --- work -------------------------------------------------------------
    def _loop(self) -> None:
        while True:
            job = self._queue.get()
            if job.cancel.is_set():
                continue
            self.current = job
            job.state, job.started = "running", time.time()
            self._changed(job)

            def step(stage, detail="", job=job):
                job.stage, job.detail = stage, detail
                self._changed(job)
            # the page's own requests run on other threads; only this one may be stopped
            on_progress(step, lambda job=job: job.cancel.is_set() and threading.current_thread() is self.thread)
            try:
                getattr(self, f"_do_{job.kind}")(job, C.load(self.config_path))
                job.state = "failed" if job.error else "done"
            except Cancelled:
                job.state = "cancelled"
            except Exception as e:  # noqa: BLE001
                log.exception("Job failed") if log.level <= logging.DEBUG else log.error("%s", e)
                job.state, job.error = "failed", str(e)
            finally:
                on_progress(None)
                job.finished = time.time()
                self.current = None
                self._changed(job)
                if job.kind != "check":
                    self.publish({"type": "library"})

    @staticmethod
    def _tid(a, cfg) -> str:
        from ..analysis import store_path
        return store_path(cfg, Path(a.path)).stem

    def _do_get(self, job: Job, cfg) -> None:
        from ..analysis import load_stored
        from ..cli import export
        from ..pipeline import get
        path = get(job.args["query"], cfg)
        a = load_stored(cfg, path) if path else None
        if not a:
            job.error = "No copy passed the checks. Open the log to see why each one was rejected."
            return
        export([a], cfg, cfg["export"]["targets"])
        job.tracks = [self._tid(a, cfg)]
        job.title = f"{a.artist} - {a.title}" if a.artist else a.title

    def _do_analyze(self, job: Job, cfg) -> None:
        from ..analysis import analyze
        from ..cli import export
        files = list(iter_audio(job.args["paths"]))
        job.total = len(files)
        if not files:
            job.error = "No audio files found there."
            return
        done, failed = [], []
        for i, f in enumerate(files, 1):
            check_cancelled()
            job.index, job.detail = i, f.name
            self._changed(job)
            log.info("=== %s", f.name)
            try:
                a = analyze(f, cfg, force=bool(job.args.get("force")))
                done.append(a)
                job.tracks.append(self._tid(a, cfg))
                self.publish({"type": "library"})
            except Exception as e:  # noqa: BLE001
                log.error("Failed: %s: %s", f.name, e)
                failed.append(f.name)
        if done:
            export(done, cfg, cfg["export"]["targets"])
        if failed:
            job.error = (f"{len(failed)} of {len(files)} files failed: " if len(files) > 1 else "Failed: ") \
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

    def _do_export(self, job: Job, cfg) -> None:
        from ..analysis import all_stored
        from ..cli import export
        export(all_stored(cfg), cfg, job.args.get("targets") or cfg["export"]["targets"])

    def _do_models(self, job: Job, cfg) -> None:
        import argparse

        from ..cli import cmd_models
        from ..util import progress
        progress("models")
        cmd_models(argparse.Namespace(force=False), cfg)
