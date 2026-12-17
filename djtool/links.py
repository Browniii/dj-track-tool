"""Reads what a link points at: one song, or a playlist, album or set with many. Only asks the sites themselves, no audio.

Spotify: its embed page (names, artists, length, release date, up to 100 songs), spotDL when that fails or for longer lists.
Everything else: yt-dlp, plus SoundCloud's oEmbed for the names its sets leave out."""
from __future__ import annotations

import html
import json
import re
import tempfile
from concurrent.futures import ThreadPoolExecutor, wait
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import requests

from .util import log, run, which, ytdlp

SHORT = ("on.soundcloud.com", "spotify.link", "spoti.fi", "bit.ly", "snd.sc")
EMBED_MAX = 100                                  # Spotify's embed page lists no more


def _host(url: str) -> str:
    return (urlparse(url).hostname or "").lower().removeprefix("www.").removeprefix("m.").removeprefix("music.")


def unfold(url: str, cfg) -> str:
    """Share links (on.soundcloud.com/...) -> the address they lead to. "spotify:track:x" -> https."""
    url = url.strip()
    if m := re.match(r"^spotify:(track|album|playlist|artist):(\w+)$", url):
        return f"https://open.spotify.com/{m[1]}/{m[2]}"
    if _host(url) in SHORT:
        try:
            with requests.get(url, timeout=10, stream=True, headers={"User-Agent": "Mozilla/5.0"}) as r:
                return r.url
        except requests.RequestException:
            return url
    return url


def is_list(url: str) -> bool:
    """Decided by the address alone, so a link to one song costs nothing extra."""
    host, u = _host(url), urlparse(url)
    q, path = parse_qs(u.query), u.path.strip("/")
    if host in ("youtube.com", "youtu.be", "youtube-nocookie.com"):
        lst = q.get("list", [""])[0]
        if lst.startswith("RD") and ("v" in q or host == "youtu.be"):
            return False                         # YouTube's endless mix around a video: the video is meant
        return bool(lst) or bool(re.match(r"^(@|channel/|c/|user/)", path))
    if host == "open.spotify.com":
        return bool(re.search(r"(^|/)(playlist|album|artist)/", path))
    if host == "soundcloud.com":
        parts = path.split("/")
        return "sets" in parts or len(parts) == 1 or parts[-1] in ("tracks", "likes", "popular-tracks", "albums", "reposts")
    if host.endswith("bandcamp.com"):
        return path.startswith("album/") or path in ("", "music")
    return "/playlist" in u.path or "/album" in u.path


def _get(url: str, params: dict | None = None):
    return requests.get(url, params=params, timeout=12, headers={"User-Agent": "Mozilla/5.0"})


def oembed(url: str) -> dict:
    """Title and cover of one Spotify or SoundCloud song."""
    base = "https://soundcloud.com/oembed" if "soundcloud.com" in url else "https://open.spotify.com/oembed"
    try:
        r = _get(base, {"url": url, "format": "json"})
        return r.json() if r.ok else {}
    except (requests.RequestException, ValueError):
        return {}


def spotify(url: str) -> dict:
    """What Spotify's embed page says about a song, album or playlist, or {}."""
    m = re.search(r"/(track|album|playlist|artist)/(\w+)", url)
    if not m:
        return {}
    try:
        page = _get(f"https://open.spotify.com/embed/{m[1]}/{m[2]}").text
        state = re.search(r'id="__NEXT_DATA__"[^>]*>(.*?)</script>', page, re.S)
        e = json.loads(state[1])["props"]["pageProps"]["state"]["data"]["entity"]
    except (requests.RequestException, ValueError, KeyError, TypeError) as x:
        log.debug("spotify embed: %s", x)
        return {}
    images = (e.get("visualIdentity") or {}).get("image") or (e.get("coverArt") or {}).get("sources") or []
    cover = max(images, key=lambda i: i.get("maxWidth") or i.get("width") or 0, default={}).get("url", "")
    cover = re.sub(r"^https://image-cdn-\w+\.spotifycdn\.com/image/", "https://i.scdn.co/image/", cover)
    return {"kind": m[1], "title": e.get("name") or e.get("title") or "", "by": e.get("subtitle") or "", "cover": cover,
            "artists": [a["name"] for a in e.get("artists") or [] if a.get("name")], "duration": (e.get("duration") or 0) / 1000,
            "date": ((e.get("releaseDate") or {}).get("isoString") or "")[:10],
            "songs": [{"url": "https://open.spotify.com/track/" + t["uri"].split(":")[-1], "title": t.get("title") or "",
                       "artist": (t.get("subtitle") or "").replace("\xa0", " "), "duration": (t.get("duration") or 0) / 1000}
                      for t in e.get("trackList") or [] if str(t.get("uri", "")).startswith("spotify:track:")]}


def spotdl(url: str, cfg, timeout: int = 1800) -> list[dict]:
    exe = which("spotdl", cfg["tools"].get("spotdl"))
    if not exe:
        raise RuntimeError("Spotify didn't answer, and spotDL isn't installed. Run setup again.")
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "list.spotdl"
        run([exe, "save", url, "--save-file", str(out)], timeout=timeout)
        return json.loads(out.read_text(encoding="utf-8"))


def _spotify_list(url: str, cfg, full: bool) -> dict:
    d = {} if full else spotify(url)
    if not d.get("songs"):
        songs = [{"url": s["url"], "title": s["name"], "artist": ", ".join(s.get("artists") or [s.get("artist", "")]), "duration": s.get("duration") or 0,
                  "cover": s.get("cover_url") or ""} for s in spotdl(url, cfg)]
        return {"title": d.get("title") or "Spotify", "songs": songs, "more": False}
    if d["kind"] == "album":
        for s in d["songs"]:
            s["cover"] = d["cover"]
    return {"title": d["title"], "songs": d["songs"], "more": len(d["songs"]) >= EMBED_MAX}


def _bandcamp_page(url: str) -> tuple[str, str]:
    """Cover and artist of an album page."""
    try:
        page = _get(url).text
    except requests.RequestException:
        return "", ""
    cover, name = re.search(r'<meta property="og:image" content="([^"]+)"', page), re.search(r'<meta name="title" content="[^"]*, by ([^"]+)"', page)
    return cover[1] if cover else "", html.unescape(name[1]) if name else ""


def _name_from(entry: dict) -> tuple[str, str]:
    """oEmbed's "Life Abroad by Kaiyan" -> title, artist."""
    title, by = entry.get("title") or "", entry.get("author_name") or ""
    if by and title.endswith(f" by {by}"):
        title = title[:-len(f" by {by}")]
    if " - " in title:                               # on a label's page
        by, title = (x.strip() for x in title.split(" - ", 1))
    return title, by


def expand(url: str, cfg, full: bool = False) -> dict:
    """{"title", "songs": [{url, title, artist, duration, cover}], "more": there are songs it didn't list}"""
    if _host(url) == "open.spotify.com":
        out = _spotify_list(url, cfg, full)
    else:
        d = json.loads(ytdlp(["-J", "--flat-playlist", "--no-warnings", "--yes-playlist", "--ignore-errors", url], cfg, timeout=300))
        own = max(d.get("thumbnails") or [], key=lambda t: t.get("width") or 0, default={}).get("url") or d.get("thumbnail") or ""
        by = ""
        if "bandcamp.com" in url:
            own, by = _bandcamp_page(url)
        songs = []
        for x in d.get("entries") or [d]:
            if not x or (x.get("title") or "") in ("[Deleted video]", "[Private video]") or x.get("ie_key") == "YoutubeTab":
                continue
            small = next((t["url"] for t in x.get("thumbnails") or [] if (t.get("width") or 0) >= 120), x.get("thumbnail") or "")
            songs.append({"url": x.get("url") or x.get("webpage_url") or url, "title": x.get("title") or "", "artist": re.sub(r"\s+- Topic$", "", x.get("artist") or x.get("uploader") or x.get("channel") or by),
                          "duration": x.get("duration") or 0, "cover": small or (own if "bandcamp" in url or "soundcloud" in url else "")})
        out = {"title": d.get("title") or url, "songs": songs, "more": False}
    _fill(out["songs"])
    return out


def _fill(songs: list[dict]) -> None:
    """Names and covers the list itself didn't have. Takes at most a few seconds; without them the list still works."""
    todo = [s for s in songs if (not s["title"] or not s.get("cover")) and re.search(r"spotify\.com|soundcloud\.com", s["url"])]

    def one(s):
        d = oembed(s["url"])
        if not s["title"]:
            s["title"], s["artist"] = _name_from(d)
        s["cover"] = s.get("cover") or d.get("thumbnail_url") or ""
    pool = ThreadPoolExecutor(12)
    wait([pool.submit(one, s) for s in todo], timeout=20)
    pool.shutdown(wait=False, cancel_futures=True)
    for s in songs:                                  # still nameless: the address usually says it
        s["title"] = s["title"] or urlparse(s["url"]).path.rstrip("/").split("/")[-1].replace("-", " ")
        s.setdefault("cover", "")
