"""Lossless files without Soulseek, only from places that are allowed to give them away:

  1. Internet Archive: releases with a Creative Commons or public domain licence
  2. SoundCloud: the original file, when the artist switched its download on
When neither has the song, shops(): where it can be bought as FLAC or WAV. Streaming services aren't here: their lossless
streams are copy-protected."""
from __future__ import annotations

import json
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote, quote_plus

import requests

from . import online
from .models import Reference
from .util import log, run, safe_name, which

EXT = {"flac", "wav", "aiff", "aif"}


@dataclass
class Direct:
    source: str
    title: str
    url: str
    ext: str
    score: float = 100.0
    username: str = ""

    def describe(self) -> str:
        return f"{self.title} [{self.ext.upper()}] from {self.source}"


def _archive(ref: Reference, cfg):
    words = [re.sub(r'[^\w\s]', " ", online._plain(x) or x).strip() for x in (ref.artist, ref.title)]
    if not all(words):
        return
    q = f'mediatype:audio AND format:(Flac) AND licenseurl:(*creativecommons* OR *publicdomain*) AND "{words[0]}" AND "{words[1]}"'
    d = online._ask("https://archive.org/advancedsearch.php", cfg, 1, **{"q": q, "fl[]": "identifier", "rows": 5, "output": "json"}) or {}
    for doc in d.get("response", {}).get("docs", []):
        item = online._ask(f"https://archive.org/metadata/{quote(doc['identifier'])}", cfg, 1) or {}
        info = item.get("metadata", {})
        for f in item.get("files", []):
            ext = Path(f.get("name", "")).suffix.lower().lstrip(".")
            if ext not in EXT:
                continue
            length = str(f.get("length") or "0")
            secs = sum(float(x) * 60 ** i for i, x in enumerate(reversed(length.split(":")))) if re.fullmatch(r"[\d:.]+", length) else 0
            artist = f.get("creator") or f.get("artist") or info.get("creator") or ""
            name = {"title": f.get("title") or Path(f["name"]).stem, "artist": artist if isinstance(artist, str) else ", ".join(artist), "duration": secs}
            if (score := online.fits(ref.artist, ref.title, ref.duration or 0, name)) >= 78:
                yield Direct("Internet Archive", f"{name['artist']} - {name['title']}", f"https://archive.org/download/{quote(doc['identifier'])}/{quote(f['name'])}", ext, score)


def _soundcloud(ref: Reference, cfg):
    for x in online.yt_search(cfg, "scsearch6", f"{ref.artist} {ref.title}"):
        own = next((f for f in x.get("formats") or [] if f.get("format_id") == "download" and (f.get("ext") or "").lower() in EXT), None)
        found = online.from_upload(x, ref.artist, "SoundCloud")
        if own and (score := online.fits(ref.artist, ref.title, ref.duration or 0, found)) >= 78:
            yield Direct("SoundCloud", f"{found['artist']} - {found['title']}", x["webpage_url"], own["ext"].lower(), score)


def search(ref: Reference, cfg) -> list[Direct]:
    out: list[Direct] = []
    for place in (_archive, _soundcloud):
        try:
            out += place(ref, cfg)
        except Exception as e:  # noqa: BLE001
            log.info("  %s didn't answer (%s)", place.__name__.strip("_"), type(e).__name__)
    return sorted(out, key=lambda c: -c.score)


def download(c: Direct, cfg, dest: Path) -> Path | None:
    tmp = Path(tempfile.mkdtemp(prefix="direct-", dir=dest))
    log.info("Downloading %s", c.describe())
    f = tmp / f"{safe_name(c.title)}.{c.ext}"
    if c.source == "SoundCloud":
        run([which("yt-dlp", cfg["tools"].get("yt_dlp")), "-f", "download", "--no-playlist", "--no-warnings", "-o", str(f.with_suffix(".%(ext)s")), c.url], timeout=1800, check=False)
        return next((p for p in tmp.iterdir() if p.suffix.lower().lstrip(".") in EXT), None)
    with requests.get(c.url, stream=True, timeout=60, headers={"User-Agent": cfg["databases"]["user_agent"]}) as r:
        if not r.ok:
            return None
        with f.open("wb") as out:
            for part in r.iter_content(1 << 20):
                out.write(part)
    return f


def shops(ref: Reference, cfg) -> list[dict]:
    """Pages where the song is sold as a lossless file: its own Bandcamp page if there is one, then searches."""
    q = " ".join(x for x in (ref.artist, ref.title) if x)
    out = []
    try:
        best = max(((online.fits(ref.artist, ref.title, 0, f), f) for f in online.bandcamp(cfg, ref.artist, ref.title)), key=lambda x: x[0], default=(0, {}))
        if best[0] >= 78:
            out.append({"name": "Bandcamp", "url": best[1]["url"]})
    except Exception as e:  # noqa: BLE001
        log.debug("bandcamp: %s", e)
    if not out:
        out.append({"name": "Bandcamp", "url": f"https://bandcamp.com/search?item_type=t&q={quote_plus(q)}"})
    return out + [{"name": "Beatport", "url": f"https://www.beatport.com/search?q={quote_plus(q)}"},
                  {"name": "Qobuz", "url": f"https://www.qobuz.com/us-en/search/tracks/{quote(q, safe='')}"}]
