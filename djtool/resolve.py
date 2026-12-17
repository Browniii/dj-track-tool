"""Turn a link or a text query into a Reference (artist, title, duration...).

Uses existing tools:
  * yt-dlp  - YouTube, SoundCloud, Bandcamp, Beatport previews, Mixcloud and
              ~1800 other sites (metadata and, for checking, the audio)
  * spotDL  - Spotify links (metadata incl. ISRC, plus a matching YouTube URL)
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from rapidfuzz import fuzz

from . import identify, links
from .models import Reference
from .util import AUDIO_EXTS, log, ytdlp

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


def resolve(query: str, cfg, work: Path | None = None) -> Reference:
    """`work`: a folder where the link's audio may be put, when only the sound can tell which song it is."""
    query = query.strip()
    if not is_url(query) and not query.startswith("spotify:"):
        artist, title = split_artist_title(query)
        return Reference(query=query, artist=artist, title=title, how="link" if artist else "guess")
    query = links.unfold(query, cfg)
    return _resolve_spotify(query, cfg) if "open.spotify.com" in query else _resolve_ytdlp(query, cfg, work)


def _facts(data: dict, artist: str) -> dict:
    """What the site says about the release. The day of an upload is not the day a song came out, so it only counts on
    Bandcamp, and on SoundCloud when the artist uploaded it."""
    day = data.get("release_date") or ""
    site, by = (data.get("extractor_key") or "").lower(), data.get("uploader") or ""
    if not day and ("bandcamp" in site or "soundcloud" in site and fuzz.ratio(by.lower(), artist.lower()) >= 85):
        day = data.get("upload_date") or ""
    date = f"{day[:4]}-{day[4:6]}-{day[6:8]}" if re.fullmatch(r"\d{8}", str(day)) else str(data.get("release_year") or "")
    genre = data.get("genre") or ""
    return {k: v for k, v in {"album": data.get("album") or "", "date": date, "genre": genre if len(genre) < 40 else ""}.items() if v}


def _resolve_ytdlp(url: str, cfg, work: Path | None) -> Reference:
    data = json.loads(ytdlp(["-J", "--no-playlist", "--no-warnings", url], cfg))
    if data.get("entries"):                              # a link to a list that its address didn't show
        data = next((x for x in data["entries"] if x), data)
        url = data.get("webpage_url") or url
    site = (data.get("extractor_key") or data.get("extractor") or "").lower()
    ref = Reference(query=url, duration=data.get("duration"), source_url=url, audio_url=url)

    def listen():
        if not work or not cfg["databases"].get("acoustid_key"):
            return None
        from .verify import acoustid_lookup
        f = download_audio(ref, work, cfg)
        found = [x for x in (acoustid_lookup(f, cfg) if f else []) if x["artist"] and x["title"] and x["score"] >= 0.85]
        return (found[0]["artist"], found[0]["title"]) if found else None
    artist, title, ref.how = identify.named(data, cfg, listen)
    ref.artist, ref.title, ref.facts = artist.split(",")[0].strip(), clean_title(title), _facts(data, artist)
    if ref.artist and ref.title.lower().startswith(ref.artist.lower() + " - "):      # "Kaiyan - Life Abroad" by Kaiyan
        ref.title = ref.title[len(ref.artist) + 3:].strip()
    ref.album = ref.facts.get("album", "")
    # Bandcamp / SoundCloud / Beatport thumbnails are the release artwork; YouTube's are video frames, never used as covers
    ref.cover_url = data.get("thumbnail") or "" if any(s in site for s in ("bandcamp", "soundcloud", "beatport")) else ""
    ref.formats = [{"id": f.get("format_id"), "ext": (f.get("ext") or "").lower()} for f in data.get("formats") or []]
    return ref


def _resolve_spotify(url: str, cfg) -> Reference:
    if (s := links.spotify(url)) and s["kind"] == "track" and s["title"] and s["artists"]:
        return Reference(query=url, artist=s["artists"][0], title=s["title"], duration=s["duration"] or None, source_url=url, cover_url=s["cover"],
                         facts={"date": s["date"]} if s["date"] else {}, how="link")
    songs = links.spotdl(url, cfg, 180)
    if not songs:
        raise RuntimeError("Spotify has no song at this link.")
    s = songs[0]
    return Reference(query=url, artist=(s.get("artists") or [s.get("artist", "")])[0], title=s.get("name", ""), duration=s.get("duration"),
                     isrc=s.get("isrc") or "", source_url=url, audio_url=s.get("download_url") or "", album=s.get("album_name") or "",
                     cover_url=s.get("cover_url") or "", how="link",
                     facts={k: v for k, v in {"album": s.get("album_name"), "date": s.get("date"), "label": s.get("publisher")}.items() if v})


def find_upload(ref: Reference, cfg) -> str:
    """The YouTube upload of a song that was given as a Spotify link: same name, artist and version, closest length."""
    from . import online
    best = (0.0, "")
    for x in online.yt_search(cfg, "ytsearch8", f"{ref.artist} {ref.title}", flat=True):
        score = online.fits(ref.artist, ref.title, ref.duration or 0, online.from_upload(x, ref.artist, "YouTube"))
        off = abs((x.get("duration") or 0) - ref.duration) if ref.duration and x.get("duration") else 0
        if score >= 78 and off <= 12 and score - off > best[0]:
            best = (score - off, x.get("url") or x.get("webpage_url") or "")
    return best[1]


def download_audio(ref: Reference, dest: Path, cfg) -> Path | None:
    """The link's own audio, once: to compare lossless copies with it, and to keep if there is none. Kept as the site has it
    (AAC or MP3); only Opus, which Serato and Rekordbox can't open, becomes a high quality MP3."""
    if not ref.audio_url:
        ref.audio_url = find_upload(ref, cfg)
    if not ref.audio_url:
        return None
    dest.mkdir(parents=True, exist_ok=True)

    def have():
        return next((f for f in sorted(dest.glob("link.*")) if f.suffix.lower() in AUDIO_EXTS), None)
    if have():
        return have()
    try:
        ytdlp(["-f", "ba[ext=m4a]/ba[acodec^=mp3]/ba/b", "-x", "--audio-format", "opus>mp3/vorbis>mp3/aac>m4a/best", "--audio-quality", "0",
               "--no-playlist", "--no-warnings", ref.audio_url], cfg, timeout=900, out=dest / "link.%(ext)s")
    except RuntimeError as e:
        log.warning("  the link's audio can't be downloaded: %s", e)
        return None
    return have()


def download_reference_audio(ref: Reference, dest_dir: Path, cfg) -> Path | None:
    return download_audio(ref, dest_dir, cfg) if ref.source_url else None
