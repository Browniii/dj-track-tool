"""`djtool get`: link/query -> Soulseek -> verified file -> analysis -> exports."""
from __future__ import annotations

import shutil
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from . import lossless, soulseek, sources
from .analysis import analyze
from .metadata import split_mix
from .models import Reference
from .probe import probe
from .resolve import download_audio, resolve
from .util import log, progress, safe_name, to_local_path, write_json
from .verify import verify


class NotLossless(RuntimeError):
    """No good file anywhere. `shops` are pages where the song can be bought."""

    def __init__(self, why: str, shops: list[dict]):
        super().__init__(f"No free lossless copy found. {why}".strip())
        self.shops = shops


@dataclass
class Got:
    """A finished download. `warnings`: what the user should know about it."""
    path: Path
    ref: Reference
    lossless: bool
    warnings: list[str] = field(default_factory=list)
    shops: list[dict] = field(default_factory=list)


def _final_path(src: Path, ref: Reference, cfg) -> Path:
    music = cfg["music_dir"]
    if not music:
        raise RuntimeError("Set music_dir in config.yaml (where finished tracks should go).")
    music = Path(to_local_path(music)).expanduser()
    music.mkdir(parents=True, exist_ok=True)
    name = cfg["file_name_format"].format(artist=ref.artist or "Unknown", title=ref.title or src.stem)
    dst = music / (safe_name(name) + src.suffix.lower())
    n = 2
    while dst.exists():
        dst = music / (safe_name(name) + f" ({n})" + src.suffix.lower())
        n += 1
    return dst


def get(query: str, cfg) -> Path:
    return fetch(query, cfg).path


def fetch(query: str, cfg) -> Got:
    """One song: a lossless copy if there is one, else the link's own audio with a warning."""
    log.info("=== %s", query)
    progress("link")
    work = Path(tempfile.mkdtemp(prefix="get-", dir=cfg.library))
    try:
        ref = resolve(query, cfg, work)
        log.info("Looking for: %s - %s%s", ref.artist or "?", ref.title,
                 f" ({int(ref.duration // 60)}:{int(ref.duration % 60):02d})" if ref.duration else "")
        warnings = []
        if ref.how == "guess" and ref.source_url:
            warnings.append("Couldn't confirm which song this is, so check the name.")
        elif ref.how == "ai":
            warnings.append("The name comes from the AI, so check it.")
        progress("search", f"{ref.artist} - {ref.title}" if ref.artist else ref.title)
        found, why = _lossless_copy(ref, cfg, work)
        if found:
            f, ident = found
        else:
            progress("download", "the link's own audio")
            f = download_audio(ref, work, cfg) if ref.source_url and cfg["soulseek"]["link_fallback"] else None
            if not f:
                raise NotLossless(why, lossless.shops(ref, cfg))
            info = probe(f, cfg)
            log.warning("No lossless copy found. %s Keeping the link's own audio: %s %s kbps", why, info.codec, info.kbps)
            warnings.insert(0, f"No lossless copy found. Took the link's own audio instead ({info.codec.upper()}, {info.kbps} kbps).")
            ident = {"link_audio": ref.audio_url}
        dst = _final_path(f, ref, cfg)
        shutil.move(str(f), dst)
        ident = {"source": ref.source_url or ref.query, "isrc": ref.isrc, "cover_url": ref.cover_url, "facts": ref.facts, "how": ref.how, "fresh": True, **ident}
        write_json(cfg.library / "downloads" / (dst.stem + ".json"), ident)
        log.info("Saved: %s", dst)
        a = analyze(dst, cfg, identity=ident, artist=ref.artist, title=ref.title, force=True)
        return Got(Path(a.path), ref, bool(found), warnings, [] if found else lossless.shops(ref, cfg))
    finally:
        if not cfg["verify"].get("keep_reference_audio"):
            shutil.rmtree(work, ignore_errors=True)


def _lossless_copy(ref: Reference, cfg, work: Path) -> tuple[tuple[Path, dict] | None, str]:
    """((file, what is known about it), "") or (None, why not)."""
    strict = cfg["soulseek"]["lossless_only"]
    cands, why = lossless.search(ref, cfg), ""
    if soulseek.usable(cfg) and not (cands and cands[0].score >= 110):
        try:
            found = soulseek.search(ref, cfg)
            cands += [c for c in found if not strict or c.ext in soulseek.LOSSLESS_EXT]
            if found and not cands:
                why = "Soulseek only has lossy copies of this song."
        except RuntimeError as e:                        # blocked or offline: the other sources still count
            why = str(e)
            log.info("  Soulseek: %s", e)
            soulseek.pause_if_down(why)

    ref_audio = None
    ref_loaded = False
    tried = 0

    def try_batch(batch) -> tuple[Path, dict] | None:
        nonlocal ref_audio, ref_loaded, tried
        if not batch:
            return None
        for c in batch:
            log.info("  candidate %.0f: %s %s", c.score, c.describe(), f"({', '.join(c.reasons)})" if getattr(c, "reasons", None) else "")
        if not ref_loaded:
            ref_loaded = True
            ref_audio = download_audio(ref, work, cfg) if ref.source_url else None
        for cand in batch:
            tried += 1
            progress("download", cand.describe())
            src = lossless if isinstance(cand, lossless.Direct) else sources if isinstance(cand, sources.Stream) else soulseek
            try:
                f = src.download(cand, cfg, work)
            except (RuntimeError, OSError) as e:
                log.info("  %s", e)
                f = None
            if not f:
                log.info("  download failed, trying next")
                continue
            log.info("Checking %s", f.name)
            progress("verify", f.name)
            allow_ext = bool(cfg["soulseek"].get("prefer_extended")) and (
                "extended" in f.name.lower() or "club" in f.name.lower() or "original mix" in f.name.lower())
            rep = verify(f, ref, cfg, ref_audio, allow_extended=allow_ext)
            if strict and not probe(f, cfg).lossless:
                log.info("  rejected: not a lossless file")
                continue
            if not rep.ok:
                log.info("  rejected - trying the next result")
                continue
            ident = {"mix": split_mix(f.stem)[1], "soulseek_user": cand.username,
                     "downloaded_from": getattr(cand, "source", "Soulseek"),
                     "verify": rep.to_dict(), "confirmed": rep.confirmed}
            if rep.acoustid:
                ident["recording_id"] = rep.acoustid.get("recording_id", "")
            return f, ident
        return None

    if (hit := try_batch(cands)):
        return hit, ""
    if sources.enabled(cfg):                             # fallback: Tidal, Qobuz, Deezer, Amazon
        progress("search", "Fallback sources: " + (f"{ref.artist} - {ref.title}" if ref.artist else ref.title))
        try:
            more = sources.search(ref, cfg)
        except RuntimeError as e:
            log.info("  Sources: %s", e)
            why = why or str(e)
            more = []
        if (hit := try_batch(more)):
            return hit, ""
    if not tried:
        return None, why
    return None, "None of the copies passed the checks, the log says why."
