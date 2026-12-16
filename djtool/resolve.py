"""Turn a link or a text query into a Reference (artist, title, duration...).

Uses existing tools:
  * yt-dlp  - YouTube, SoundCloud, Bandcamp, Beatport previews, Mixcloud and
              ~1800 other sites (metadata and, for checking, the audio)
  * spotDL  - Spotify links (metadata incl. ISRC, plus a matching YouTube URL)
"""
from __future__ import annotations

import json
import re
import tempfile
from pathlib import Path

from .models import Reference
from .util import log, run, which

_JUNK = re.compile(
    r"\s*[\(\[](official\s*(music\s*)?(video|audio|visualizer|lyric video)|lyrics?|"
    r"hd|hq|4k|free download|out now|premiere|visualizer|audio)[\)\]]\s*", re.I)


def clean_title(title: str) -> str:
    title = _JUNK.sub(" ", title)
    title = re.sub(r"\s*\|.*$", "", title)          # "Track | Label" suffixes
    title = re.sub(r"^\s*premiere:\s*", "", title, flags=re.I)
    return re.sub(r"\s{2,}", " ", title).strip(" -")


def split_artist_title(text: str) -> tuple[str, str]:
    text = clean_title(text)
    numbered = re.match(r"^\d{1,3}\s*[-.)]\s+(.* [-–—]+ .*)$", text.strip())
    if numbered:                                         # "01 - Artist - Title", copied from a file name
        text = numbered[1]
    for sep in (" - ", " – ", " — ", " -- "):
        if sep in text:
            a, t = text.split(sep, 1)
            return a.strip(), t.strip()
    return "", text.strip()


def is_url(text: str) -> bool:
    return bool(re.match(r"^https?://", text.strip(), re.I))


def resolve(query: str, cfg) -> Reference:
    query = query.strip()
    if not is_url(query):
        artist, title = split_artist_title(query)
        return Reference(query=query, artist=artist, title=title)
    if "open.spotify.com" in query or query.startswith("spotify:"):
        return _resolve_spotify(query, cfg)
    return _resolve_ytdlp(query, cfg)


def _resolve_ytdlp(url: str, cfg) -> Reference:
    exe = which("yt-dlp", cfg["tools"].get("yt_dlp"))
    if not exe:
        raise RuntimeError("yt-dlp is needed for links. Run setup again.")
    data = json.loads(run([exe, "-J", "--no-playlist", "--no-warnings", url], timeout=120).stdout)
    if (data.get("extractor_key") or "").lower().startswith("youtube"):
        from .identify import identify
        artist, title = identify(data, cfg)
        return Reference(query=url, artist=artist, title=title, duration=data.get("duration"),
                         source_url=url, audio_url=url, album=data.get("album") or "")
    artist = data.get("artist") or data.get("creator") or ""
    title = data.get("track") or ""
    if not title:
        a2, t2 = split_artist_title(data.get("title", ""))
        title = t2
        artist = artist or a2 or (data.get("uploader") or "").removesuffix(" - Topic")
    artist = artist.split(",")[0].strip() if artist else ""
    # Bandcamp / SoundCloud / Beatport thumbnails are the release artwork;
    # YouTube thumbnails are video frames, so those aren't used as covers
    extractor = (data.get("extractor_key") or data.get("extractor") or "").lower()
    cover = data.get("thumbnail", "") if any(s in extractor for s in ("bandcamp", "soundcloud", "beatport")) else ""
    return Reference(query=url, artist=artist, title=clean_title(title),
                     duration=data.get("duration"), source_url=url, audio_url=url,
                     album=data.get("album") or "", cover_url=cover)


def _resolve_spotify(url: str, cfg) -> Reference:
    exe = which("spotdl", cfg["tools"].get("spotdl"))
    if not exe:
        raise RuntimeError("spotDL is needed for Spotify links. Run setup again.")
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "song.spotdl"
        run([exe, "save", url, "--save-file", str(out)], timeout=180)
        songs = json.loads(out.read_text(encoding="utf-8"))
    if not songs:
        raise RuntimeError(f"spotDL found nothing for {url}")
    s = songs[0]
    artists = s.get("artists") or [s.get("artist", "")]
    ref = Reference(query=url, artist=artists[0] if artists else "", title=s.get("name", ""),
                    duration=s.get("duration"), isrc=s.get("isrc") or "", source_url=url,
                    album=s.get("album_name") or "", cover_url=s.get("cover_url") or "")
    ref.audio_url = s.get("download_url") or ""
    if not ref.audio_url:
        try:  # spotDL's matcher finds the YouTube (Music) upload of the same song
            lines = run([exe, "url", url], timeout=180).stdout.splitlines()
            ref.audio_url = next((ln.strip() for ln in lines if is_url(ln.strip())), "")
        except Exception as e:  # noqa: BLE001
            log.warning("Could not find reference audio for %s: %s", url, e)
    return ref


def download_reference_audio(ref: Reference, dest_dir: Path, cfg) -> Path | None:
    """Fetch the source audio with yt-dlp so the Soulseek file can be compared to it."""
    if not ref.audio_url:
        return None
    exe = which("yt-dlp", cfg["tools"].get("yt_dlp"))
    if not exe:
        return None
    dest_dir.mkdir(parents=True, exist_ok=True)
    tmpl = str(dest_dir / "reference.%(ext)s")
    try:
        run([exe, "-x", "--audio-format", "wav", "--no-playlist", "--no-warnings",
             "-o", tmpl, ref.audio_url], timeout=600)
    except Exception as e:  # noqa: BLE001
        log.warning("Reference download failed: %s", e)
        return None
    found = sorted(dest_dir.glob("reference.*"))
    return found[0] if found else None
