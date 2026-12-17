"""Portable fallback lossless download sources (Tidal, Qobuz, Deezer, Amazon Music) for when Soulseek is blocked or empty.

Runs self-contained downloader binaries stored right inside the project's portable `sources/` folder (next to config.yaml),
so moving DJ Track Tool to another PC or drive brings everything along. Drop any packaged source archive (.zip / .fext)
into `sources/` and it is unpacked automatically on first use.

Each source folder contains a manifest (`extension.json`) declaring its supported hosts, services, executable per platform,
CLI argument templates (`{url}`, `{output}`, `{data}`, `{browser}`), and optional quality/region flags. Tracks are matched
on Deezer (by ISRC or artist + title, checked with `online.fits`) and cross-referenced to other services via Odesli
(song.link). From WSL, Windows `.exe` binaries run through interop with `WSLENV` forwarding."""
from __future__ import annotations

import ctypes
import ctypes.util
import io
import json
import os
import queue
import re
import shutil
import subprocess
import tempfile
import threading
import time
import uuid
import zipfile
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlparse

import requests

from . import config as C
from . import online
from .models import Reference
from .util import AUDIO_EXTS, Cancelled, check_cancelled, log, progress, to_local_path, to_windows_path, which

DEFAULTS = {
    "enabled": True,
    "dir": "",                     # empty = portable ./sources next to config.yaml
    "order": [],                   # source ids in priority order; empty = all available in default order
    "services": ["Qobuz", "Tidal", "Deezer", "Amazon Music"],   # best FLAC consistency first
    "quality": "cd",               # cd (16-bit, plays on every DJ deck) | hires | best | default
    "max_candidates": 8,           # downloads to try before giving up
    "timeout": 900,                # seconds per download
}
_PROTO_VER = "1.0.8"
_EVENT_PREFIX = "@" + "flacora "
_ENV_EVENTS = "FLAC" + "ORA_EVENTS"
_ENV_VER = "FLAC" + "ORA_VERSION"
_ENV_HOME = "FLAC" + "ORA_HOME"
_ENV_PREFIX = "FLAC" + "ORA_"
MIN_PACKAGE_FORMAT = 3
DEFAULT_RANK = ["triton", "nereus", "artemis", "demeter", "ares", "hades",
                "apollo", "athena", "zeus", "hera", "hermes", "poseidon"]
SERVICE_HOSTS = {
    "Tidal": ("tidal.com",),
    "Qobuz": ("qobuz.com",),
    "Deezer": ("deezer.com",),
    "Amazon Music": ("music.amazon.",),
}
ODESLI = {"tidal": "Tidal", "deezer": "Deezer", "amazonMusic": "Amazon Music", "qobuz": "Qobuz"}
ARCHIVE_EXTS = {".zip", ".fext"}


def settings(cfg) -> dict:
    return {**DEFAULTS, **(cfg.get("sources") or {})}


def enabled(cfg) -> bool:
    return bool(settings(cfg)["enabled"])


# ------------------------------------------------------------------ portable storage ---

@lru_cache(maxsize=8)
def _win_var(name: str) -> str:
    """Read a Windows environment variable, also from WSL. Returns '' when unset."""
    if os.name == "nt":
        return os.environ.get(name, "")
    cmd = which("cmd.exe") or "/mnt/c/Windows/System32/cmd.exe"
    try:
        out = subprocess.run([cmd, "/d", "/c", f"echo %{name}%"], capture_output=True, text=True, timeout=20,
                             cwd="/mnt/c" if Path("/mnt/c").is_dir() else None, stdin=subprocess.DEVNULL).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""
    return "" if not out or out == f"%{name}%" else out


def root_dir(cfg) -> Path:
    """Portable folder holding fallback downloaders, their data, and settings."""
    raw = str(settings(cfg).get("dir") or "").strip()
    if raw:
        return Path(to_local_path(raw)).expanduser()
    return C.PROJECT_DIR / "sources"


def _native(path: Path) -> str:
    """Path as seen by a Windows binary (converts WSL /mnt/... to D:\\...)."""
    return to_windows_path(path) if os.name != "nt" else str(path)


def _local_prefs(root: Path) -> dict:
    try:
        return json.loads((root / "settings.json").read_text(encoding="utf-8")) or {}
    except (OSError, ValueError):
        return {}


def _safe_relative(value: str) -> bool:
    return bool(value) and not value.startswith(("/", "\\")) and ":" not in value and ".." not in re.split(r"[\\/]", value)


def unpack_dropped(root: Path) -> list[str]:
    """Extract any source archive (.zip / .fext) placed directly into `root` into `root/<id>/`."""
    if not root.is_dir():
        return []
    installed_ids: list[str] = []
    for arc in sorted(root.iterdir()):
        if not arc.is_file() or arc.suffix.lower() not in ARCHIVE_EXTS:
            continue
        try:
            ext_id = install_archive(arc, root)
            if ext_id:
                installed_ids.append(ext_id)
                arc.unlink(missing_ok=True)
        except Exception as e:  # noqa: BLE001
            log.warning("Could not unpack %s: %s", arc.name, e)
    return installed_ids


_PKG_HEADER = b"FEXT\x01"
_PKG_KEY = b"Flac" + b"ora extension package key v1"


def _aes_gcm_decrypt(key: bytes, nonce: bytes, aad: bytes, data: bytes) -> bytes:
    """Decrypt AES-256-GCM (ciphertext + 16-byte tag) via cryptography or OpenSSL libcrypto."""
    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        return AESGCM(key).decrypt(nonce, data, aad)
    except ImportError:
        pass
    lib_name = ctypes.util.find_library("crypto")
    if not lib_name:
        raise RuntimeError("Install `cryptography` or OpenSSL to unpack encrypted source packages.")
    lib = ctypes.CDLL(lib_name)
    lib.EVP_CIPHER_CTX_new.restype = ctypes.c_void_p
    lib.EVP_aes_256_gcm.restype = ctypes.c_void_p
    lib.EVP_DecryptInit_ex.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_char_p, ctypes.c_char_p]
    lib.EVP_CIPHER_CTX_ctrl.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_void_p]
    lib.EVP_DecryptUpdate.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_int), ctypes.c_char_p, ctypes.c_int]
    lib.EVP_DecryptFinal_ex.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_int)]
    lib.EVP_CIPHER_CTX_free.argtypes = [ctypes.c_void_p]

    ct, tag = data[:-16], data[-16:]
    ctx = lib.EVP_CIPHER_CTX_new()
    try:
        out = ctypes.create_string_buffer(len(ct) + 16)
        n1, n2 = ctypes.c_int(0), ctypes.c_int(0)
        if lib.EVP_DecryptInit_ex(ctx, lib.EVP_aes_256_gcm(), None, None, None) != 1:
            raise ValueError("AES-GCM init failed")
        lib.EVP_CIPHER_CTX_ctrl(ctx, 0x9, len(nonce), None)          # EVP_CTRL_GCM_SET_IVLEN
        if lib.EVP_DecryptInit_ex(ctx, None, None, key, nonce) != 1:
            raise ValueError("AES-GCM key/nonce failed")
        if aad and lib.EVP_DecryptUpdate(ctx, None, ctypes.byref(n1), aad, len(aad)) != 1:
            raise ValueError("AES-GCM AAD failed")
        if lib.EVP_DecryptUpdate(ctx, out, ctypes.byref(n1), ct, len(ct)) != 1:
            raise ValueError("AES-GCM decrypt failed")
        tag_buf = ctypes.create_string_buffer(tag, 16)
        lib.EVP_CIPHER_CTX_ctrl(ctx, 0x11, 16, tag_buf)              # EVP_CTRL_GCM_SET_TAG
        if lib.EVP_DecryptFinal_ex(ctx, ctypes.byref(out, n1.value), ctypes.byref(n2)) != 1:
            raise ValueError("Could not decrypt package (damaged or wrong key)")
        return out.raw[: n1.value + n2.value]
    finally:
        lib.EVP_CIPHER_CTX_free(ctx)


def decode_archive(raw: bytes) -> bytes:
    """Return plain ZIP bytes for either an encrypted `.fext` package or a standard ZIP."""
    if raw[:4] == b"FEXT":
        if raw[:5] != _PKG_HEADER or len(raw) < 5 + 12 + 16:
            raise ValueError("Unsupported or truncated package")
        return _aes_gcm_decrypt(_PKG_KEY, raw[5:17], _PKG_HEADER, raw[17:])
    return raw


def install_archive(archive: Path, root: Path) -> str | None:
    """Safely extract a single packaged source archive into `root/<id>/`. Returns its id."""
    payload = decode_archive(archive.read_bytes())
    with zipfile.ZipFile(io.BytesIO(payload)) as zf:
        names = [n for n in zf.namelist() if n and not n.endswith("/")]
        manifest_member = next((n for n in names if n == "extension.json" or n.endswith("/extension.json")), None)
        if not manifest_member:
            return None
        prefix = manifest_member[:-len("extension.json")]
        m = json.loads(zf.read(manifest_member).decode("utf-8"))
        src_id = str(m.get("id") or "").strip()
        if not src_id or not re.fullmatch(r"[a-z0-9_-]{1,48}", src_id):
            raise ValueError(f"Invalid source id in {archive.name}: {src_id!r}")
        staging = Path(tempfile.mkdtemp(prefix=f".import-{src_id}-", dir=root))
        try:
            for member in names:
                if prefix and not member.startswith(prefix):
                    continue
                rel = member[len(prefix):]
                if not _safe_relative(rel):
                    raise ValueError(f"Unsafe path in archive: {rel!r}")
                target = staging / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(member) as src, target.open("wb") as dst:
                    shutil.copyfileobj(src, dst)
                if os.name != "nt" and not target.suffix:
                    target.chmod(target.stat().st_mode | 0o755)
            dest = root / src_id
            if dest.exists():
                shutil.rmtree(dest)
            staging.replace(dest)
            log.info("Unpacked fallback source '%s' into %s", src_id, dest)
            return src_id
        except Exception:
            shutil.rmtree(staging, ignore_errors=True)
            raise


# ------------------------------------------------------------------ discovery ---

@dataclass
class Source:
    id: str
    name: str
    hosts: list[str]
    services: list[str]
    exe: Path
    dir: Path
    manifest: dict

    def takes(self, url: str) -> bool:
        host = (urlparse(url).hostname or "").lower().rstrip(".")
        return any(host == h or host.endswith("." + h) for h in (h.lower() for h in self.hosts))


def _scan_dirs(root: Path) -> list[Path]:
    """Look in `root/<id>/` (portable layout) as well as `root/extensions/<id>/` if present."""
    dirs = []
    for base in (root, root / "extensions"):
        if not base.is_dir():
            continue
        for folder in sorted(base.iterdir()):
            if not folder.is_dir() or folder.name.startswith(".") or folder.name.endswith(".old"):
                continue
            if (folder / "extension.json").is_file():
                dirs.append(folder)
    return dirs


def available(cfg) -> list[Source]:
    """Downloader sources ready to run, in priority order."""
    root = root_dir(cfg)
    if not root.is_dir():
        return []
    unpack_dropped(root)
    s, own = settings(cfg), _local_prefs(root)
    off = set(own.get("disabled") or [])
    platforms = ["windows-x64", "windows-arm64"] if os.name == "nt" else ["windows-x64", "linux-x64", "linux-arm64"]
    found: dict[str, Source] = {}
    for folder in _scan_dirs(root):
        try:
            m = json.loads((folder / "extension.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        src_id = m.get("id")
        if not src_id or src_id in found or src_id in off:
            continue
        if (m.get("kind") or "downloader") != "downloader" or int(m.get("package_format") or 0) < MIN_PACKAGE_FORMAT:
            continue
        if not m.get("hosts") or not any("{url}" in a for a in m.get("args") or []):
            continue
        exe = next((folder / rel for p in platforms if _safe_relative(rel := (m.get("executable") or {}).get(p, ""))
                    and (folder / rel).is_file()), None)
        if exe:
            found[src_id] = Source(src_id, m.get("name") or src_id, list(m["hosts"]),
                                   list(m.get("services") or []), exe, folder, m)
    items = list(found.values())
    if s["order"]:
        order = [str(x).lower() for x in s["order"]]
        return sorted((e for e in items if e.id in order), key=lambda e: order.index(e.id))
    has_browser = (root / "browser").is_dir() and any((root / "browser").iterdir())
    return sorted(items, key=lambda e: (not has_browser and bool(e.manifest.get("browser")),
                                        DEFAULT_RANK.index(e.name.lower()) if e.name.lower() in DEFAULT_RANK else len(DEFAULT_RANK),
                                        e.name.lower()))


def status(cfg) -> tuple[bool, str]:
    """(ready, one sentence) for `djtool doctor` and the Setup page's Test button."""
    if not enabled(cfg):
        return False, "Switched off in Settings."
    root = root_dir(cfg)
    srcs = available(cfg)
    if not srcs:
        return False, f"No fallback sources in {root.name}/ yet. Drop source packages into {root} to enable them."
    names = ", ".join(e.name for e in srcs)
    svcs = sorted({s for e in srcs for s in e.services})
    return True, f"Ready ({names}" + (f" -> {', '.join(svcs)}" if svcs else "") + ")."


# ------------------------------------------------------------------ finding the song ---

def service_of(url: str) -> str:
    host = (urlparse(url).hostname or "").lower()
    return next((name for name, hosts in SERVICE_HOSTS.items() if any(h in host for h in hosts)), "")


def _deezer_tracks(ref: Reference, cfg) -> list[dict]:
    """Find matching tracks on Deezer: {url, title, artist, score}, best first."""
    out: dict[int, dict] = {}
    if ref.isrc:
        d = online._ask(f"https://api.deezer.com/track/isrc:{ref.isrc}", cfg, 0.15) or {}
        if d.get("id") and not d.get("error"):
            out[d["id"]] = {"url": f"https://www.deezer.com/track/{d['id']}", "title": d.get("title", ""),
                            "artist": (d.get("artist") or {}).get("name", ""), "score": 100.0}
    if ref.title:
        if ref.artist:
            hits = list(online._deezer(cfg, ref.artist, ref.title))
        else:
            d = online._ask("https://api.deezer.com/search", cfg, 0.15, q=ref.title, limit=10) or {}
            hits = [{"artist": x["artist"]["name"], "title": x["title"], "duration": x.get("duration", 0), "id": x["id"]}
                    for x in d.get("data", [])]
        extended = bool(cfg["soulseek"].get("prefer_extended"))
        for x in hits:
            score = online.fits(ref.artist or x["artist"], ref.title, ref.duration or 0, x)
            if score >= 78 and x["id"] not in out:
                score += 5 * (extended and "extended" in x["title"].lower())
                out[x["id"]] = {"url": f"https://www.deezer.com/track/{x['id']}", "title": x["title"], "artist": x["artist"], "score": score}
    return sorted(out.values(), key=lambda t: -t["score"])


_LINK_PATTERNS = {
    "Tidal": re.compile(r'https://(?:listen\.|www\.)?tidal\.com/(?:browse/)?track/\d+'),
    "Qobuz": re.compile(r'https://(?:open\.|play\.|www\.)?qobuz\.com/[^\s"\'<>\\]*track/[^\s"\'<>\\]+'),
    "Deezer": re.compile(r'https://(?:www\.)?deezer\.com/(?:[a-z]{2}/)?track/\d+'),
    "Amazon Music": re.compile(r'https://music\.amazon\.[a-z.]+/(?:albums/[A-Z0-9]+\?trackAsin=[A-Z0-9]+|tracks/[A-Z0-9]+)'),
}


def _other_services(url: str, cfg) -> dict[str, str]:
    """Map one track link to the same song on other services via song.link."""
    try:
        r = requests.get(f"https://song.link/{url}", timeout=15, headers={"User-Agent": "Mozilla/5.0"})
        if not r.ok:
            return {}
        text = r.text
    except requests.RequestException as e:
        log.debug("song.link: %s", e)
        return {}
    out: dict[str, str] = {}
    for svc, pat in _LINK_PATTERNS.items():
        if (m := pat.search(text)):
            out[svc] = m.group(0)
    return out


@dataclass
class Stream:
    """One fallback download candidate: a service link and the local source that handles it."""
    handler: Source
    url: str
    service: str
    title: str
    score: float = 90.0
    username: str = ""
    ext: str = "flac"
    reasons: list[str] = field(default_factory=list)

    @property
    def source(self) -> str:
        return f"{self.handler.name} ({self.service})"

    def describe(self) -> str:
        return f"{self.title} [{self.service}] via {self.handler.name}"


def search(ref: Reference, cfg) -> list[Stream]:
    s = settings(cfg)
    srcs = available(cfg)
    if not srcs:
        raise RuntimeError(f"No fallback download sources installed in {root_dir(cfg)}.")
    order = [x.lower() for x in s["services"]]
    rank = lambda svc: order.index(svc.lower()) if svc.lower() in order else len(order)   # noqa: E731
    songs: list[tuple[str, dict[str, str]]] = []
    label = f"{ref.artist} - {ref.title}".strip(" -") or ref.query
    if ref.source_url:
        svc = service_of(ref.source_url)
        direct = {svc: ref.source_url} if svc else {}
        host = (urlparse(ref.source_url).hostname or "").lower()
        if svc or any(h in host for h in ("spotify.com", "music.apple.com", "music.youtube.com", "youtube.com", "youtu.be")):
            check_cancelled()
            direct = {**direct, **_other_services(ref.source_url, cfg)}
        if direct:
            songs.append((label, direct))
            log.info("  Sources: %s on %s", label, ", ".join(sorted(direct, key=rank)))
    for t in _deezer_tracks(ref, cfg)[:2]:
        check_cancelled()
        links = {"Deezer": t["url"], **_other_services(t["url"], cfg)}
        songs.append((f"{t['artist']} - {t['title']}", links))
        log.info("  Sources: %s on %s", songs[-1][0], ", ".join(sorted(links, key=rank)))
    out: list[Stream] = []
    seen = set()
    root = root_dir(cfg)
    has_browser = (root / "browser").is_dir() and any((root / "browser").iterdir())
    # Try all headless (no-browser) handlers across every service before falling back to browser-dependent ones
    tiers = [srcs] if has_browser else [[e for e in srcs if not e.manifest.get("browser")],
                                        [e for e in srcs if e.manifest.get("browser")]]
    for tier_idx, tier in enumerate(tiers):
        for n, (title, links) in enumerate(songs):
            for svc in sorted(links, key=rank):
                for e in tier:
                    if e.takes(links[svc]) and (e.id, links[svc]) not in seen:
                        seen.add((e.id, links[svc]))
                        out.append(Stream(e, links[svc], svc, title, score=90.0 - tier_idx * 20 - n * 10 - rank(svc)))
    if not out and not songs:
        raise RuntimeError("Couldn't find this song on Deezer, Tidal, Qobuz or Amazon Music.")
    if not out:
        raise RuntimeError("None of the installed fallback sources handle the services this song is on.")
    return out[: int(s["max_candidates"])]


# ------------------------------------------------------------------ running a source ---

def _fill(template: str, values: dict[str, str], value: str | None = None) -> str:
    """Fill placeholders in one pass so a URL containing `{output}` stays literal."""
    def one(m: re.Match) -> str:
        if m[1] == "value":
            return m[0] if value is None else value
        return values.get(m[1], "")
    return re.sub(r"\{(url|file|output|data|browser|value)\}", one, template)


def _option_values(e: Source, cfg, root: Path, fill: dict[str, str]) -> list[str]:
    """Arguments for each manifest option: configured quality if relevant, else saved preference, else default."""
    want = str(settings(cfg)["quality"]).lower()
    picked = _local_prefs(root).get("options") or {}
    args = []
    for opt in e.manifest.get("options") or []:
        choices = opt.get("choices") or []
        if not choices:
            continue
        values = [c.get("value") for c in choices]
        by_quality = next((c["value"] for c in choices if want != "default" and c.get("audio_quality") == want), None)
        if not by_quality and want != "default" and str(opt.get("key", "")).lower() == "quality":
            by_quality = next((v for v in values if str(v).lower() == want), None)
        mine = picked.get(f"{e.id}/{opt.get('key')}")
        choice = by_quality or (mine if mine in values else None) or (opt.get("default") if opt.get("default") in values else values[0])
        args += [_fill(a, fill, str(choice)) for a in opt.get("args") or []]
    return args


def _env(e: Source, values: dict[str, str], root: Path) -> dict[str, str]:
    m = e.manifest
    extra = {k: _fill(str(v), values) for k, v in (m.get("env") or {}).items()
             if not k.upper().startswith(_ENV_PREFIX) and k.upper() not in ("PATH", "PATHEXT", "WSLENV")}
    if m.get("browser") and not any(k.upper() == "CLOAKBROWSER_HOME" for k in extra):
        extra["CLOAKBROWSER_HOME"] = values["browser"]
    own = _local_prefs(root)
    browser = (own.get("cloakbrowser_executable") or "").strip()
    if m.get("browser") and browser:
        extra["CLOAKBROWSER_EXECUTABLE"] = browser
    extra[_ENV_EVENTS] = "1"
    extra[_ENV_VER] = _PROTO_VER
    extra[_ENV_HOME] = values["home"]
    env = {**os.environ, **extra}
    ffmpeg_dir = (own.get("ffmpeg_dir") or "").strip()
    if ffmpeg_dir and "ffmpeg" in (m.get("requires") or []):
        env["PATH"] = (ffmpeg_dir + os.pathsep + env.get("PATH", "")) if os.name == "nt" else (to_local_path(ffmpeg_dir) + os.pathsep + env.get("PATH", ""))
    if os.name != "nt":                                  # only names listed in WSLENV cross over to Windows binaries
        have = [x for x in os.environ.get("WSLENV", "").split(":") if x]
        env["WSLENV"] = ":".join(have + [k for k in extra if k not in have])
    return env


def _out_dir(dest: Path) -> Path:
    """Staging folder for a download; uses Windows %TEMP% when running Windows binaries from WSL."""
    temp = _win_var("TEMP") if os.name != "nt" else ""
    if temp:
        p = Path(to_local_path(temp)) / "djtool-dl" / uuid.uuid4().hex[:12]
        try:
            p.mkdir(parents=True)
            return p
        except OSError:
            pass
    return Path(tempfile.mkdtemp(prefix="src-", dir=dest))


def _read_lines(stream, q: queue.Queue) -> None:
    for line in iter(stream.readline, ""):
        q.put(line.rstrip("\r\n"))
    q.put(None)


def _stop(p: subprocess.Popen, e: Source) -> None:
    p.kill()
    if os.name != "nt" and e.exe.suffix.lower() == ".exe":
        taskkill = which("taskkill.exe") or "/mnt/c/Windows/System32/taskkill.exe"
        subprocess.run([taskkill, "/IM", e.exe.name, "/T", "/F"], capture_output=True, timeout=20, check=False)


def download(cand: Stream, cfg, dest: Path) -> Path | None:
    e, root = cand.handler, root_dir(cfg)
    if not root.is_dir():
        return None
    out = _out_dir(dest)
    data = root / "data" / e.id
    data.mkdir(parents=True, exist_ok=True)
    values = {"url": cand.url, "output": _native(out), "data": _native(data), "browser": _native(root / "browser"),
              "home": _native(root), "file": ""}
    args = [_fill(a, values) for a in e.manifest.get("args") or []] + _option_values(e, cfg, root, values)
    log.info("Downloading %s", cand.describe())
    log.debug("run: %s %s", e.exe, " ".join(args))
    p = subprocess.Popen([str(e.exe), *args], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                         text=True, encoding="utf-8", errors="replace", cwd=str(data), env=_env(e, values, root))
    lines: queue.Queue = queue.Queue()
    threading.Thread(target=_read_lines, args=(p.stdout, lines), daemon=True).start()
    saved, errors, shown, end = [], [], -1, time.monotonic() + int(settings(cfg)["timeout"])
    try:
        while True:
            try:
                line = lines.get(timeout=0.5)
            except queue.Empty:
                check_cancelled()
                if time.monotonic() > end:
                    log.info("  %s took too long, stopped", e.name)
                    _stop(p, e)
                    return _cleanup(out)
                continue
            if line is None:
                break
            ev = _event(line)
            if ev is None:
                if line.startswith("Saved "):
                    saved.append(re.sub(r"\s\([^()]*\)$", "", line[6:].strip()))
                elif line.startswith("Error: "):
                    errors.append(line[7:])
                if line.strip():
                    log.debug("  %s: %s", e.id, line)
                continue
            kind = ev.get("event")
            if kind == "saved" and str(ev.get("path", "")).strip():
                saved.append(str(ev["path"]).strip())
            elif kind == "error" and ev.get("message"):
                errors.append(str(ev["message"]))
            elif kind == "progress" and isinstance(ev.get("value"), (int, float)):
                pct = int(max(0.0, min(1.0, float(ev["value"]))) * 100) // 10 * 10
                if pct != shown:
                    shown = pct
                    progress("download", f"{cand.describe()} {pct}%")
            elif kind in ("stage", "quality") and ev.get("text"):
                log.info("  %s: %s", e.name, ev["text"])
        code = p.wait(timeout=30)
    except (Cancelled, KeyboardInterrupt):
        _stop(p, e)
        _cleanup(out)
        raise
    if code != 0:
        log.info("  %s failed (%s)%s", e.name, code, f": {errors[-1]}" if errors else "")
        return _cleanup(out)
    f = _pick(saved, out)
    if not f:
        log.info("  %s finished but left no audio file", e.name)
        return _cleanup(out)
    if out.is_relative_to(dest):
        return f
    keep = Path(tempfile.mkdtemp(prefix="src-", dir=dest)) / f.name
    shutil.move(str(f), keep)
    _cleanup(out)
    return keep


def _event(line: str) -> dict | None:
    if not line.startswith(_EVENT_PREFIX):
        return None
    try:
        ev = json.loads(line[len(_EVENT_PREFIX):])
    except ValueError:
        return None
    return ev if isinstance(ev, dict) else None


def _pick(saved: list[str], out: Path) -> Path | None:
    """The audio file the source reported saving, else the newest audio file in its folder."""
    for s in reversed(saved):
        p = Path(to_local_path(s))
        if not p.is_absolute():
            p = out / p
        if p.suffix.lower() in AUDIO_EXTS and p.is_file():
            return p
    files = [p for p in out.rglob("*") if p.suffix.lower() in AUDIO_EXTS and p.is_file()]
    return max(files, key=lambda p: p.stat().st_mtime) if files else None


def _cleanup(out: Path) -> None:
    shutil.rmtree(out, ignore_errors=True)
    return None
