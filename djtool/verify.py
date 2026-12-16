"""Double-checking a downloaded file before it goes into the library.

Checks (each uses an existing tool):
  * duration         - ffprobe, against the link's duration
  * identity         - Chromaprint (fpcalc) + AcoustID/MusicBrainz lookup
  * same recording   - Chromaprint raw fingerprints of the file vs the link's audio
  * real quality     - fakeflac-go spectrum cutoff (catches MP3s re-saved as FLAC
                       and 128k files re-encoded as 320k)
"""
from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path

import numpy as np
from rapidfuzz import fuzz

from .models import Reference
from .probe import AudioInfo, probe
from .util import log, run, which


@dataclass
class Check:
    name: str
    status: str          # pass | fail | warn | skip
    detail: str = ""


@dataclass
class VerifyReport:
    path: str
    checks: list[Check] = field(default_factory=list)
    acoustid: dict = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return not any(c.status == "fail" for c in self.checks)

    @property
    def confirmed(self) -> bool:
        return any(c.name in ("acoustid", "reference") and c.status == "pass" for c in self.checks)

    def add(self, name, status, detail=""):
        self.checks.append(Check(name, status, detail))
        log.info("  %-10s %-4s %s", name, status.upper(), detail)

    def to_dict(self):
        return {"path": self.path, "ok": self.ok, "confirmed": self.confirmed,
                "checks": [asdict(c) for c in self.checks], "acoustid": self.acoustid}


# ------------------------------------------------------------ fingerprints ---

def raw_fingerprint(path: Path, cfg, length: int = 120) -> np.ndarray | None:
    exe = which("fpcalc", cfg["tools"].get("fpcalc"))
    if not exe:
        return None
    out = run([exe, "-raw", "-json", "-length", str(length), str(path)], timeout=300).stdout
    fp = json.loads(out).get("fingerprint") or []
    return np.array(fp, dtype=np.int64).astype(np.uint32)


_POP8 = np.array([bin(i).count("1") for i in range(256)], dtype=np.uint8)


def _popcount(x: np.ndarray) -> np.ndarray:
    """Number of set bits in each uint32."""
    x = np.ascontiguousarray(x, dtype=np.uint32)
    return _POP8[x.view(np.uint8)].reshape(-1, 4).sum(axis=1, dtype=np.int64)


def fingerprint_similarity(a: np.ndarray, b: np.ndarray, min_overlap: int = 80) -> float:
    """Best bit-agreement (0..1) between two raw Chromaprint fingerprints over all
    alignments. Same recording usually scores > 0.75, unrelated audio ~0.5."""
    if a is None or b is None or len(a) < min_overlap or len(b) < min_overlap:
        return 0.0
    best = 0.0
    # compare a window of `a` against every offset of `b` (and vice versa) so
    # extended mixes / longer intros still line up
    win = a[: min(len(a), 400)]
    for src, dst in ((win, b), (b[: min(len(b), 400)], a)):
        n = len(src)
        for off in range(-n + min_overlap, len(dst) - min_overlap + 1, 1):
            s0, d0 = max(0, -off), max(0, off)
            m = min(n - s0, len(dst) - d0)
            if m < min_overlap:
                continue
            errs = _popcount(src[s0:s0 + m] ^ dst[d0:d0 + m]).sum()
            sim = 1.0 - errs / (32.0 * m)
            if sim > best:
                best = sim
    return float(best)


def acoustid_lookup(path: Path, cfg) -> list[dict]:
    key = cfg["databases"].get("acoustid_key")
    if not key:
        return []
    import acoustid  # pyacoustid (uses fpcalc)
    results = []
    try:
        for score, rid, title, artist in acoustid.match(key, str(path)):
            results.append({"score": score, "recording_id": rid, "title": title or "", "artist": artist or ""})
    except acoustid.AcoustidError as e:
        log.warning("AcoustID lookup failed: %s", e)
    return results


def _names_match(ref: Reference, title: str, artist: str) -> float:
    def norm(s):
        return re.sub(r"[\(\[].*?[\)\]]", "", s or "").lower()
    t = fuzz.token_set_ratio(norm(ref.title), norm(title))
    a = fuzz.token_set_ratio(norm(ref.artist), norm(artist)) if ref.artist else 100
    return min(t, a)


# ------------------------------------------------------------------ quality ---

def spectrum_score(path: Path, cfg) -> int | None:
    exe = which("fakeflac-go", cfg["tools"].get("fakeflac")) or which("fakeflac", None)
    if not exe:
        return None
    out = run([exe, str(path)], timeout=300, check=False).stdout
    m = re.search(r":\s*(\d+)\s*$", out.strip().splitlines()[-1] if out.strip() else "")
    return int(m.group(1)) if m else None


def quality(path: Path, info: AudioInfo, cfg) -> dict:
    """What the song list shows. Only lossless files can be fake: an MP3 doesn't claim to be more than it is."""
    q = {"lossless": info.lossless, "kbps": info.kbps, "score": None, "fake": None}
    if info.lossless:
        q["score"] = spectrum_score(path, cfg)
        if q["score"] is not None:
            q["fake"] = q["score"] < cfg["verify"]["min_spectrum_score"]
    return q


# ------------------------------------------------------------------- main ---

def verify(path: Path, ref: Reference | None, cfg, reference_audio: Path | None = None,
           allow_extended: bool = False) -> VerifyReport:
    v = cfg["verify"]
    rep = VerifyReport(path=str(path))
    try:
        info: AudioInfo = probe(path, cfg)
    except Exception as e:  # noqa: BLE001
        rep.add("decode", "fail", f"ffprobe can't read the file: {e}")
        return rep
    rep.add("decode", "pass", f"{info.codec} {info.sample_rate} Hz {info.kbps} kbps {info.duration:.1f}s")

    # duration
    if ref and ref.duration:
        diff = info.duration - ref.duration
        if abs(diff) <= v["max_duration_diff"]:
            rep.add("duration", "pass", f"{diff:+.1f}s vs source")
        elif allow_extended and diff > 0:
            rep.add("duration", "warn", f"{diff:+.0f}s longer than source (extended version?)")
        else:
            rep.add("duration", "fail", f"{diff:+.0f}s vs source ({ref.duration:.0f}s)")
    else:
        rep.add("duration", "skip", "source length unknown")

    # identity through AcoustID
    matches = acoustid_lookup(path, cfg) if ref else []
    if matches:
        best = max(matches, key=lambda m: (_names_match(ref, m["title"], m["artist"]), m["score"]))
        rep.acoustid = best
        nm = _names_match(ref, best["title"], best["artist"])
        if nm >= 80:
            rep.add("acoustid", "pass", f"{best['artist']} - {best['title']} ({best['score']:.2f})")
        else:
            rep.add("acoustid", "fail" if v["require_fingerprint_match"] else "warn",
                    f"fingerprint says '{best['artist']} - {best['title']}'")
    else:
        rep.add("acoustid", "skip", "no AcoustID key or no match in the database")

    # same audio as the link
    if reference_audio:
        fa = raw_fingerprint(reference_audio, cfg, 120)
        fb = raw_fingerprint(path, cfg, 900)
        sim = fingerprint_similarity(fa, fb)
        if sim >= v["min_reference_similarity"]:
            rep.add("reference", "pass", f"matches the link's audio ({sim:.0%})")
        else:
            rep.add("reference", "fail" if v["require_fingerprint_match"] else "warn",
                    f"doesn't match the link's audio ({sim:.0%})")
    else:
        rep.add("reference", "skip", "no audio from the link to compare")

    # fake lossless / upscaled lossy
    score = spectrum_score(path, cfg)
    if score is None:
        rep.add("spectrum", "skip", "fakeflac-go not installed")
    elif info.lossless:
        status = "pass" if score >= v["min_spectrum_score"] else "fail"
        rep.add("spectrum", status, f"{score}% of spectrum present"
                + ("" if status == "pass" else " - probably a lossy file saved as lossless"))
    else:
        low = info.kbps >= 256 and score < 75
        rep.add("spectrum", "warn" if low else "pass",
                f"{score}% of spectrum" + (" - looks upscaled from a low bitrate" if low else ""))

    if not rep.confirmed:
        rep.add("identity", "warn", "could not confirm it's the right song (no fingerprint evidence)")
    return rep
