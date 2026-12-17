"""Official cover art, from the most trustworthy source that has it:

  1. the link itself (Spotify cover via spotDL, Bandcamp/SoundCloud artwork via yt-dlp)
  2. Cover Art Archive (MusicBrainz release found by AcoustID/ISRC)
  3. iTunes Search API (up to 1400x1400, no key needed)
  4. Deezer API (1000x1000, no key needed)

Images are cached in <library>/art and embedded by the tags exporter.
"""
from __future__ import annotations

import re
from pathlib import Path

import requests
from rapidfuzz import fuzz

from .models import Analysis
from .util import file_id, log

TIMEOUT = 20
PLAIN_MIX = re.compile(r"\s*[(\[](extended|original|radio|club|full)( (mix|edit|version))?[)\]]", re.I)


def _get(url: str, ua: str, **params) -> requests.Response | None:
    try:
        r = requests.get(url, params=params or None, headers={"User-Agent": ua}, timeout=TIMEOUT)
        return r if r.ok else None
    except requests.RequestException:
        return None


def _match(a_artist: str, a_title: str, artist: str, title: str) -> bool:
    t = fuzz.token_set_ratio(a_title.lower(), title.lower())
    ar = fuzz.token_set_ratio(a_artist.lower(), artist.lower()) if a_artist else 100
    return t >= 80 and ar >= 70


def candidates(a: Analysis, ua: str) -> list[tuple[str, str]]:
    """(source, image url) in order of preference."""
    out: list[tuple[str, str]] = []
    if a.identity.get("cover_url"):
        out.append(("link", a.identity["cover_url"]))
    if a.db_tags.get("online", {}).get("cover"):
        out.append(("online", a.db_tags["online"]["cover"]))
    for rid in a.db_tags.get("musicbrainz", {}).get("releases", [])[:3]:
        out.append(("coverartarchive", f"https://coverartarchive.org/release/{rid}/front-1200"))
    plain = PLAIN_MIX.sub("", a.title).strip()               # shops often leave out "(Extended Mix)"
    for title in dict.fromkeys(t for t in (a.title, plain) if t):
        r = _get("https://itunes.apple.com/search", ua, term=f"{a.artist} {title}", entity="song", limit=8)
        for it in (r.json().get("results", []) if r else []):
            if _match(a.artist, title, it.get("artistName", ""), it.get("trackName", "")) and it.get("artworkUrl100"):
                out.append(("itunes", it["artworkUrl100"].replace("100x100bb", "1400x1400bb")))
                break
        q = f'artist:"{a.artist}" track:"{title}"' if a.artist else title
        r = _get("https://api.deezer.com/search", ua, q=q)
        for it in (r.json().get("data", []) if r else []):
            if _match(a.artist, title, it.get("artist", {}).get("name", ""), it.get("title", "")):
                cover = it.get("album", {}).get("cover_xl")
                if cover:
                    out.append(("deezer", cover))
                break
        if any(source in ("itunes", "deezer") for source, _ in out):
            break
    return out


def fetch(a: Analysis, cfg) -> tuple[bytes, str, str] | None:
    """Returns (image bytes, mime, source) or None. Cached per track."""
    cache = cfg.library / "art"
    cache.mkdir(parents=True, exist_ok=True)
    fid = file_id(a.path)
    for ext, mime in ((".jpg", "image/jpeg"), (".png", "image/png")):
        f = cache / f"{fid}{ext}"
        if f.exists():
            return f.read_bytes(), mime, "cache"
    ua = cfg["databases"]["user_agent"]
    for source, url in candidates(a, ua):
        r = _get(url, ua)
        if not r or len(r.content) < 5000:          # skip placeholders / errors
            continue
        mime = "image/png" if r.content[:8].startswith(b"\x89PNG") else "image/jpeg"
        (cache / f"{fid}{'.png' if mime == 'image/png' else '.jpg'}").write_bytes(r.content)
        log.info("  cover art: %s", source)
        return r.content, mime, source
    log.info("  cover art: none found")
    return None


def has_art(path: Path) -> bool:
    import mutagen
    f = mutagen.File(str(path))
    if f is None:
        return False
    if getattr(f, "pictures", None):
        return True
    tags = getattr(f, "tags", None)
    if tags is None:
        return False
    if hasattr(tags, "getall"):
        return bool(tags.getall("APIC"))
    return "covr" in tags or "METADATA_BLOCK_PICTURE" in tags


def embedded(path: Path) -> tuple[bytes, str] | None:
    """(image bytes, mime) of the artwork inside a file."""
    import base64

    import mutagen
    from mutagen.flac import Picture
    f = mutagen.File(str(path))
    if f is None:
        return None
    if getattr(f, "pictures", None):
        return f.pictures[0].data, f.pictures[0].mime or "image/jpeg"
    tags = getattr(f, "tags", None)
    if not tags:
        return None
    if hasattr(tags, "getall"):
        pics = tags.getall("APIC")
        return (pics[0].data, pics[0].mime or "image/jpeg") if pics else None
    if tags.get("covr"):
        data = bytes(tags["covr"][0])
        return data, "image/png" if data.startswith(b"\x89PNG") else "image/jpeg"
    if tags.get("metadata_block_picture"):
        pic = Picture(base64.b64decode(tags["metadata_block_picture"][0]))
        return pic.data, pic.mime or "image/jpeg"
    return None


def embed(a: Analysis, cfg) -> None:
    path = Path(a.path)
    if not cfg["tags"].get("cover_art", True):
        return
    if has_art(path) and not cfg["tags"].get("replace_cover_art", False):
        return
    got = fetch(a, cfg)
    if not got:
        return
    put(path, got[0], got[1])


def put(path: Path, data: bytes, mime: str) -> None:
    """Write a cover into a file."""
    import base64

    import mutagen
    from mutagen.flac import FLAC, Picture
    from mutagen.id3 import APIC
    from mutagen.mp4 import MP4, MP4Cover
    from mutagen.oggvorbis import OggVorbis

    f = mutagen.File(str(path))
    if isinstance(f, FLAC):
        pic = Picture()
        pic.type, pic.mime, pic.desc, pic.data = 3, mime, "Front cover", data
        f.clear_pictures()
        f.add_picture(pic)
    elif isinstance(f, MP4):
        fmt = MP4Cover.FORMAT_PNG if mime == "image/png" else MP4Cover.FORMAT_JPEG
        f["covr"] = [MP4Cover(data, imageformat=fmt)]
    elif isinstance(f, OggVorbis):
        pic = Picture()
        pic.type, pic.mime, pic.desc, pic.data = 3, mime, "Front cover", data
        f["METADATA_BLOCK_PICTURE"] = [base64.b64encode(pic.write()).decode("ascii")]
    else:
        if f.tags is None:
            f.add_tags()
        f.tags.delall("APIC")
        f.tags.add(APIC(encoding=3, mime=mime, type=3, desc="Front cover", data=data))
    f.save()
