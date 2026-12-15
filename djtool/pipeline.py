"""`djtool get`: link/query -> Soulseek -> verified file -> analysis -> exports."""
from __future__ import annotations

import shutil
import tempfile
from pathlib import Path

from . import soulseek
from .analysis import analyze
from .metadata import split_mix
from .models import Reference
from .resolve import download_reference_audio, resolve
from .util import log, progress, safe_name, to_local_path, write_json
from .verify import verify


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


def get(query: str, cfg) -> Path | None:
    log.info("=== %s", query)
    progress("link")
    ref = resolve(query, cfg)
    log.info("Looking for: %s - %s%s", ref.artist or "?", ref.title,
             f" ({int(ref.duration // 60)}:{int(ref.duration % 60):02d})" if ref.duration else "")

    work = Path(tempfile.mkdtemp(prefix="get-", dir=cfg.library))
    try:
        ref_audio = download_reference_audio(ref, work / "ref", cfg) if ref.audio_url else None
        progress("search", f"{ref.artist} - {ref.title}" if ref.artist else ref.title)
        cands = soulseek.search(ref, cfg)
        for c in cands:
            log.info("  candidate %.0f: %s %s", c.score, c.describe(), f"({', '.join(c.reasons)})" if c.reasons else "")

        tried = 0
        attempts = [(c, None) for c in cands] or [(None, None)]
        for cand, _ in attempts:
            tried += 1
            progress("download", cand.describe() if cand else "")
            f = soulseek.download(cand, cfg, work) if cand else soulseek.download_best_effort(ref, cfg, work)
            if not f:
                log.info("  download failed, trying next")
                continue
            log.info("Checking %s", f.name)
            progress("verify", f.name)
            allow_ext = bool(cfg["soulseek"].get("prefer_extended")) and (
                "extended" in f.name.lower() or "club" in f.name.lower() or "original mix" in f.name.lower())
            rep = verify(f, ref, cfg, ref_audio, allow_extended=allow_ext)
            if not rep.ok:
                log.info("  rejected - trying the next result")
                continue
            mix = split_mix(f.stem)[1]                  # version named in the Soulseek file
            dst = _final_path(f, ref, cfg)
            shutil.move(str(f), dst)
            ident = {"source": ref.source_url or ref.query, "isrc": ref.isrc, "cover_url": ref.cover_url,
                     "mix": mix,
                     "soulseek_user": cand.username if cand else "",
                     "verify": rep.to_dict(), "confirmed": rep.confirmed}
            if rep.acoustid:
                ident["recording_id"] = rep.acoustid.get("recording_id", "")
            write_json(cfg.library / "downloads" / (dst.stem + ".json"), ident)
            log.info("Saved: %s", dst)
            analyze(dst, cfg, identity=ident, artist=ref.artist, title=ref.title, force=True)
            return dst
        log.error("No result passed the checks after %d tries: %s", tried, query)
        return None
    finally:
        if not cfg["verify"].get("keep_reference_audio"):
            shutil.rmtree(work, ignore_errors=True)
