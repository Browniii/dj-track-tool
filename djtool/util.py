"""Small helpers: running external tools, paths, logging."""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import threading
import time
from functools import lru_cache
from pathlib import Path
from typing import Sequence

log = logging.getLogger("djtool")


class ToolMissing(RuntimeError):
    """An external program the step needs is not installed."""


class Cancelled(BaseException):
    """The user stopped the job. Not an Exception, so "log it and go on" handlers let it through."""


_progress_listener = None
_cancel_check = None


def on_progress(listener, cancelled=None) -> None:
    """Set (or clear, with None) the function that hears about each step.
    `cancelled` is asked now and then whether to stop; a running program is then ended."""
    global _progress_listener, _cancel_check
    _progress_listener, _cancel_check = listener, cancelled


def check_cancelled() -> None:
    if _cancel_check and _cancel_check():
        raise Cancelled()


def progress(stage: str, detail: str = "") -> None:
    """Say which step is starting: link, search, download, verify, beats, key..."""
    check_cancelled()
    if _progress_listener:
        _progress_listener(stage, detail)


def which(name: str, configured: str | None = None) -> str | None:
    """Find an executable, preferring an explicit path from the config."""
    if configured:
        p = Path(os.path.expanduser(configured))
        if p.exists():
            return str(p)
    return shutil.which(name)


def require(name: str, configured: str | None = None) -> str:
    exe = which(name, configured)
    if not exe:
        raise ToolMissing(f"'{name}' was not found. Run setup again or set its path in config.yaml.")
    return exe


def run(cmd: Sequence[str], timeout: int | None = None, check: bool = True,
        cwd: str | Path | None = None) -> subprocess.CompletedProcess:
    """Run a command and capture text output."""
    shown = ["***" if i and str(cmd[i - 1]) in ("--pass", "--password") else str(c) for i, c in enumerate(cmd)]
    log.debug("run: %s", " ".join(shown))       # never write the Soulseek password to the log
    args = list(map(str, cmd))
    p = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                         text=True, encoding="utf-8", errors="replace", cwd=cwd)
    end = time.monotonic() + timeout if timeout else None
    while True:                                  # wake up twice a second so a job can be stopped
        try:
            out, err = p.communicate(timeout=0.5)
            break
        except subprocess.TimeoutExpired:
            if _cancel_check and _cancel_check():
                p.kill()
                p.communicate()
                raise Cancelled() from None
            if end and time.monotonic() > end:
                p.kill()
                p.communicate()
                raise subprocess.TimeoutExpired(args, timeout) from None
    proc = subprocess.CompletedProcess(args, p.returncode, out, err)
    if check and proc.returncode != 0:
        tail = (proc.stderr or proc.stdout or "").strip()[-2000:]
        raise RuntimeError(f"{Path(str(cmd[0])).name} failed ({proc.returncode}): {tail}")
    return proc


def gentle(on: bool) -> None:
    """Keep the calling thread and every program it starts from now on out of the way of the PC's other work: half of the
    processor at most, at low priority. Threads of the page itself aren't touched, so the app stays quick."""
    if not hasattr(os, "sched_setaffinity"):
        return
    cores = os.cpu_count() or 2
    try:
        os.sched_setaffinity(0, range(max(1, cores // 2) if on else cores))
        os.setpriority(os.PRIO_PROCESS, threading.get_native_id(), 10 if on else 0)
    except OSError:                                      # going back to normal priority isn't always allowed
        pass


def give_back() -> None:
    """Return memory that is free but still held to the system."""
    import ctypes
    import gc
    gc.collect()
    try:
        ctypes.CDLL("libc.so.6").malloc_trim(0)
    except (OSError, AttributeError):
        pass


@lru_cache(maxsize=1)
def _stacher() -> str:
    """The yt-dlp of Stacher (a Windows app for it), which keeps itself up to date and brings everything it needs."""
    places = [Path.home() / ".stacher"] if os.name == "nt" else Path("/mnt/c/Users").glob("*/.stacher") if Path("/mnt/c/Users").exists() else []
    return next((str(p / "yt-dlp.exe") for p in places if (p / "yt-dlp.exe").is_file()), "")


def ytdlp(args: Sequence[str], cfg, timeout: int = 120, out: Path | None = None) -> str:
    """Run yt-dlp, and when it fails once more with Stacher's if that is installed (sites change, one of them is often newer).
    `out`: path of the file to write, with yt-dlp's %(ext)s. Returns what it printed."""
    own, error = which("yt-dlp", cfg["tools"].get("yt_dlp")), RuntimeError("yt-dlp is needed for links. Run setup again.")
    for exe in filter(None, (own, _stacher())):
        stacher = exe != own
        cmd = [exe, *args[:-1]]
        if out:
            cmd += ["-o", to_windows_path(out) if stacher else str(out)]
        if stacher and (Path(exe).parent / "ffmpeg.exe").exists():
            cmd += ["--ffmpeg-location", to_windows_path(Path(exe).parent)]
        try:
            return run([*cmd, args[-1]], timeout=timeout, cwd=Path(exe).parent if stacher else None).stdout
        except (RuntimeError, OSError, subprocess.TimeoutExpired) as e:
            error = e
            log.info("  yt-dlp%s failed: %s", " (Stacher)" if stacher else "", _reason(e))
    raise RuntimeError(_reason(error)) from None


def _reason(e: Exception) -> str:
    lines = [ln for ln in str(e).splitlines() if "ERROR:" in ln]
    return re.sub(r"^.*?ERROR:\s*(\[[^\]]+\]\s*)?", "", lines[-1])[:300] if lines else str(e).splitlines()[0][:300] if str(e) else type(e).__name__


def file_id(path: str | Path) -> str:
    """Stable id for a file: hash of its resolved path."""
    return hashlib.sha1(str(Path(path).resolve()).encode("utf-8")).hexdigest()[:16]


def safe_name(text: str, max_len: int = 150) -> str:
    text = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "", text).strip().rstrip(".")
    return text[:max_len] or "track"


def to_windows_path(path: str | Path) -> str:
    """Convert a WSL path (/mnt/d/...) to a Windows path (D:\\...).

    Uses `wslpath` when available (it also handles \\\\wsl$ paths), with a
    plain /mnt/<drive>/ rewrite as fallback. On native Windows, returns as is.
    """
    p = str(path)
    if os.name == "nt":
        return str(Path(p).resolve())
    folder, _, name = p.rpartition("/")
    if folder and name:                                  # asking per folder keeps exports of big libraries fast
        win = _windows_folder(folder)
        if win:
            return win.rstrip("\\") + "\\" + name
    m = re.match(r"^/mnt/([a-zA-Z])/(.*)$", p)
    if m:
        return f"{m.group(1).upper()}:\\" + m.group(2).replace("/", "\\")
    return p


@lru_cache(maxsize=10000)
def _windows_folder(folder: str) -> str:
    if shutil.which("wslpath"):
        try:
            return run(["wslpath", "-w", folder]).stdout.strip()
        except Exception:  # noqa: BLE001
            pass
    return ""


def to_local_path(path: str) -> str:
    """Convert a Windows path given on the command line to a path usable here."""
    if os.name == "nt":
        return path
    m = re.match(r"^([a-zA-Z]):[\\/](.*)$", path)
    if m:
        if shutil.which("wslpath"):
            try:
                return run(["wslpath", "-u", path]).stdout.strip()
            except Exception:  # noqa: BLE001
                pass
        return f"/mnt/{m.group(1).lower()}/" + m.group(2).replace("\\", "/")
    return path


def read_json(path: Path, default=None):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def write_json(path: Path, data, indent: int | None = 2) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=indent, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


AUDIO_EXTS = {".mp3", ".flac", ".wav", ".aiff", ".aif", ".m4a", ".mp4", ".ogg", ".opus", ".alac", ".aac"}


def iter_audio(paths: Sequence[str | Path]):
    for p in paths:
        p = Path(to_local_path(str(p)))
        if p.is_dir():
            for f in sorted(p.rglob("*")):
                if f.suffix.lower() in AUDIO_EXTS and f.is_file():
                    yield f
        elif p.suffix.lower() in AUDIO_EXTS and p.exists():
            yield p
        else:
            log.warning("Skipping %s (not an audio file or folder)", p)
