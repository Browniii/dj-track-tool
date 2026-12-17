"""Soulseek search + download through Sockseek (formerly sldl / slsk-batchdl).

Flow:
  1. `sockseek "<artist=..,title=..,length=..>" --print json-all` lists every
     result Sockseek found, already sorted by its own ranking.
  2. We re-rank with DJ-specific rules (lossless first, right version, length).
  3. Candidates are downloaded one at a time as slsk:// links, so the caller can
     verify each file and move on to the next one if it fails.
If Sockseek's JSON can't be read, we fall back to letting Sockseek download its
own top pick with our format preferences.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

from rapidfuzz import fuzz

from .models import Reference
from .util import AUDIO_EXTS, log, require, run, which

# other programs that log in to Soulseek: Windows process name -> what people call it
OTHER_CLIENTS = {"nicotine+.exe": "Nicotine+", "nicotine.exe": "Nicotine+", "soulseekqt.exe": "SoulseekQt", "slskd.exe": "slskd"}
NOBODY = "Nobody on Soulseek is sharing this right now. Try a shorter search, or try again later."
BLOCKED = ("Soulseek accepts the login, but then nothing comes back, not even for very common words. Most likely this network "
           "blocks Soulseek, which schools, dorms and offices often do. Trying another connection, like a phone hotspot, will tell.")
LOSSLESS_EXT = {"flac", "wav", "aiff", "aif", "alac"}
VERSION_WORDS = ["radio edit", "club mix", "a cappella", "sped up", "remix", "edit", "radio", "live", "acapella", "a cappella", "instrumental",
                 "bootleg", "cover", "karaoke", "sped up", "slowed", "nightcore", "mashup",
                 "vip", "rework", "dub", "clean", "dirty", "intro", "extended"]


@dataclass
class Candidate:
    username: str
    filename: str                 # full Soulseek path (backslashes)
    size: int = 0
    bitrate: int = 0
    length: float = 0.0
    sample_rate: int = 0
    raw: dict = field(default_factory=dict)
    score: float = 0.0
    reasons: list[str] = field(default_factory=list)

    @property
    def ext(self) -> str:
        return Path(self.filename.replace("\\", "/")).suffix.lower().lstrip(".")

    @property
    def basename(self) -> str:
        return Path(self.filename.replace("\\", "/")).stem

    @property
    def link(self) -> str:
        return f"slsk://{self.username}/{self.filename.replace(chr(92), '/')}"

    def describe(self) -> str:
        q = self.ext.upper() + (f" {self.bitrate}kbps" if self.bitrate and self.ext not in LOSSLESS_EXT else "")
        ln = f" {int(self.length // 60)}:{int(self.length % 60):02d}" if self.length else ""
        return f"{self.basename} [{q}{ln}] from {self.username}"


def _sockseek(cfg) -> str:
    return require("sockseek", cfg["soulseek"].get("sockseek_path") or None)


def _auth(cfg) -> list[str]:
    s = cfg["soulseek"]
    if not s.get("username") or not s.get("password"):
        raise RuntimeError("Add your Soulseek username and password to config.yaml (soulseek section).")
    return ["--user", s["username"], "--pass", s["password"]]


def build_query(ref: Reference) -> str:
    def clean(v: str) -> str:          # commas separate properties in Sockseek's syntax
        return " ".join(v.replace(",", " ").split())
    parts = []
    if ref.artist:
        parts.append(f"artist={clean(ref.artist)}")
    parts.append(f"title={clean(ref.title or ref.query)}")
    if ref.duration:
        parts.append(f"length={int(round(ref.duration))}")
    return ", ".join(parts)


# ---------------------------------------------------------------- parsing ---

_KEYS = {
    "user": ("username", "user", "peer"),
    "file": ("filename", "fullpath", "path", "file", "name"),
    "size": ("size", "filesize"),
    "bitrate": ("bitrate", "br"),
    "length": ("length", "duration", "seconds"),
    "sr": ("samplerate", "sample_rate", "sr"),
}


def _get(d: dict, kind: str):
    low = {k.lower(): v for k, v in d.items()}
    for k in _KEYS[kind]:
        if k in low and low[k] not in (None, ""):
            return low[k]
    return None


def parse_candidates(text: str) -> list[Candidate]:
    """Read Sockseek's JSON output without depending on its exact layout."""
    docs = []
    for chunk in [text] + text.splitlines():
        chunk = chunk.strip()
        if chunk[:1] in "[{":
            try:
                docs.append(json.loads(chunk))
                if chunk is text:
                    break
            except json.JSONDecodeError:
                continue
    found: list[Candidate] = []
    seen = set()

    def walk(node, user=None):
        if isinstance(node, list):
            for x in node:
                walk(x, user)
            return
        if not isinstance(node, dict):
            return
        u = _get(node, "user") or user
        if isinstance(u, dict):                  # Sockseek nests it: {"User": {"Username": ...}, "File": {...}}
            u = _get(u, "user") or user
        f = _get(node, "file")
        if u and isinstance(f, str) and Path(f.replace("\\", "/")).suffix.lower() in AUDIO_EXTS:
            key = (u, f)
            if key not in seen:
                seen.add(key)
                found.append(Candidate(
                    username=str(u), filename=f,
                    size=int(_get(node, "size") or 0),
                    bitrate=int(_get(node, "bitrate") or 0),
                    length=float(_get(node, "length") or 0),
                    sample_rate=int(_get(node, "sr") or 0), raw=node))
        for v in node.values():
            if isinstance(v, (list, dict)):
                walk(v, u)

    for d in docs:
        walk(d)
    return found


# ---------------------------------------------------------------- ranking ---

def rank(cands: list[Candidate], ref: Reference, cfg) -> list[Candidate]:
    s = cfg["soulseek"]
    prefs = [f.lower() for f in s["preferred_formats"]]
    want = f"{ref.artist} {ref.title}".lower()
    ref_words = want
    for c in cands:
        score, why = 0.0, []
        # quality
        if c.ext in LOSSLESS_EXT:
            score += 40
            why.append("lossless")
        elif c.bitrate >= s["min_bitrate"]:
            score += 25
        elif c.bitrate:
            score += max(0, c.bitrate - 128) / 12
            why.append(f"low bitrate {c.bitrate}")
        if c.ext in prefs:
            score += (len(prefs) - prefs.index(c.ext)) * 2
        # name match
        name = re.sub(r"^\d+[\s._-]+", "", c.basename.lower())
        sim = fuzz.token_set_ratio(want, name) if want.strip() else 50
        score += sim * 0.4
        # version words that the reference didn't ask for
        name_full = c.filename.lower()
        rest = Path(name_full.replace("\\", "/")).name      # only judge the file name, not folders
        for w in VERSION_WORDS:                            # longest phrases first, each counted once
            if re.search(rf"\b{re.escape(w)}\b", rest) and w not in ref_words:
                rest = re.sub(rf"\b{re.escape(w)}\b", " ", rest)
                if w in ("extended", "club mix") and s.get("prefer_extended"):
                    score += 8
                    why.append("extended")
                else:
                    score -= 15
                    why.append(f"'{w}' not requested")
        if s.get("prefer_extended") and "original mix" in name_full:
            score += 5
        # length
        if ref.duration and c.length:
            diff = abs(c.length - ref.duration)
            if diff > s["length_tolerance"] and not (s.get("prefer_extended") and "extended" in name_full
                                                     and c.length > ref.duration):
                score -= min(30, diff)
                why.append(f"length off by {diff:.0f}s")
        c.score, c.reasons = round(score, 1), why
    return sorted(cands, key=lambda c: c.score, reverse=True)


# ------------------------------------------------------------- operations ---

class NothingFound(RuntimeError):
    """The search itself ran, but nobody answered."""


_paused_until: float = 0.0


def usable(cfg) -> bool:
    """True when Soulseek has credentials and wasn't just seen blocked/unreachable."""
    s = cfg["soulseek"]
    return bool(s.get("username") and s.get("password") and time.monotonic() >= _paused_until)


def pause_if_down(why: str, seconds: float = 900.0) -> None:
    """Skip Soulseek for a while after a network block/outage so batch downloads fall back right away."""
    global _paused_until
    if why == BLOCKED or "Couldn't connect to Soulseek" in why:
        _paused_until = time.monotonic() + seconds
        log.info("  Soulseek looks blocked or offline; skipping it for %d min.", int(seconds // 60))


def other_client() -> str:
    """Name of another Soulseek program that is open on this PC, or ""."""
    try:
        out = run([which("tasklist.exe") or "tasklist.exe", "/FO", "CSV", "/NH"], timeout=15, check=False).stdout.lower()
    except (OSError, subprocess.SubprocessError):
        return ""
    return next((name for exe, name in OTHER_CLIENTS.items() if f'"{exe}"' in out), "")


def _why_nothing(text: str) -> str:
    """Turn Sockseek's own log into one sentence for the user."""
    low = text.lower()
    if re.search(r"invalid ?pass|wrong password|login (was )?(failed|rejected)|failed to log ?in", low):
        return "Soulseek didn't accept the login. Check the username and password in Settings."
    if "logged in as" not in low:
        return "Couldn't connect to Soulseek. Check your internet connection and try again."
    client = other_client()
    if client:
        return (f"Soulseek sent no results, and {client} is open. Soulseek allows one connection per account, so the two "
                f"keep cutting each other off. Quit {client} completely, then try again.")
    return NOBODY


def _answers(cfg) -> bool:
    """Does any search get results? Asks for a word that thousands of people share."""
    out = run([_sockseek(cfg), "title=love", *_auth(cfg), "--print", "results", "-vv", "--no-write-index"],
              timeout=60, check=False)
    found = re.search(r"(\d+) results found", out.stdout + out.stderr)
    return not found or int(found[1]) > 0


def search(ref: Reference, cfg) -> list[Candidate]:
    exe = _sockseek(cfg)
    q = build_query(ref)
    log.info("Searching Soulseek: %s", q)
    fd, name = tempfile.mkstemp(prefix="slsk-", suffix=".log")   # the JSON output leaves out why a search failed
    os.close(fd)
    proc = run([exe, q, *_auth(cfg), "--print", "json-all", "--no-write-index", "--log-file", name,
                "--format", ",".join(cfg["soulseek"]["preferred_formats"] + ["m4a", "ogg"]),
                "--length-tol", str(max(cfg["soulseek"]["length_tolerance"], 3) if not
                                    cfg["soulseek"].get("prefer_extended") else 600)],
               timeout=max(60, cfg["soulseek"]["search_timeout"] * 4), check=False)
    said = Path(name).read_text(encoding="utf-8", errors="replace")
    Path(name).unlink(missing_ok=True)
    cands = parse_candidates(proc.stdout)
    if not cands and proc.stdout.strip() in ("", "[]"):
        for line in said.splitlines()[-12:]:
            log.debug("sockseek: %s", line.replace(cfg["soulseek"]["password"], "***"))
        why = _why_nothing(said + proc.stderr)
        raise NothingFound(BLOCKED if why == NOBODY and not _answers(cfg) else why)
    if not cands:
        log.warning("Couldn't read candidates from Sockseek (exit %s). Output tail: %s",
                    proc.returncode, (proc.stderr or proc.stdout)[-400:])
    else:
        global _paused_until
        _paused_until = 0.0
    return rank(cands, ref, cfg)[: cfg["soulseek"]["max_candidates"]]


def _newest_audio(folder: Path) -> Path | None:
    files = [p for p in folder.rglob("*") if p.suffix.lower() in AUDIO_EXTS and p.is_file()
             and not p.name.endswith(".incomplete")]
    return max(files, key=lambda p: p.stat().st_mtime) if files else None


def download(cand: Candidate, cfg, dest: Path) -> Path | None:
    exe = _sockseek(cfg)
    tmp = Path(tempfile.mkdtemp(prefix="slsk-", dir=dest))
    log.info("Downloading %s", cand.describe())
    run([exe, cand.link, *_auth(cfg), "-o", str(tmp), "--no-write-index"], timeout=1800, check=False)
    f = _newest_audio(tmp)
    if not f:
        shutil.rmtree(tmp, ignore_errors=True)
    return f


def download_best_effort(ref: Reference, cfg, dest: Path) -> Path | None:
    """Fallback: let Sockseek choose and download with our preferences."""
    exe = _sockseek(cfg)
    s = cfg["soulseek"]
    tmp = Path(tempfile.mkdtemp(prefix="slsk-", dir=dest))
    run([exe, build_query(ref), *_auth(cfg), "-o", str(tmp), "--no-write-index",
         "--pref-format", ",".join(s["preferred_formats"]),
         "--pref-min-bitrate", str(s["min_bitrate"]),
         "--length-tol", str(s["length_tolerance"])], timeout=1800, check=False)
    return _newest_audio(tmp)
