"""Album, year, label, ISRC and cover of a song. iTunes, Deezer and MusicBrainz first; songs they don't have are looked up on
Bandcamp, Discogs (needs a free token), SoundCloud and YouTube. One service that is down never stops the others.

Every answer is checked: the name, the artist, the version (a remix is not the original) and the length have to fit.
Nothing is better than the wrong album."""
from __future__ import annotations

import json
import re
import time

import requests
from rapidfuzz import fuzz

from . import dbtags, metadata
from .util import log, run, which

PLAIN = {"original", "extended", "radio", "album", "single", "version", "mix", "edit", "main", "club", "full", "long", "short", "explicit", "remastered",
         "remaster", "the"}
OTHER = re.compile(r"\w+mix\b|\blive\b|sped|speed|slowed|reverb|nightcore|hours?\b|boosted|\b8d\b|cover|karaoke|acoustic|mashup", re.I)
MIXES = re.compile(r"\b(live (at|from|in|on)|dj[- ]?mix|mixed by|continuous mix|essential mix|boiler room|radio show|podcast|mixtape|anthology|compilation|greatest hits|fabric ?\d+|various)\b|\((live|mixed|dj mix)\)", re.I)
_last: dict[str, float] = {}


def _ask(url: str, cfg, every: float, **params):
    """JSON of a service, or None. `every`: seconds it wants between two questions (iTunes allows about 20 a minute)."""
    host, post = url.split("/")[2], params.pop("post", None)
    for turn in range(2):
        wait = every - (time.monotonic() - _last.get(host, -99))
        if wait > 0:
            time.sleep(wait)
        _last[host] = time.monotonic()
        try:
            head = {"User-Agent": cfg["databases"]["user_agent"]}
            r = requests.post(url, json=post, headers=head, timeout=12) if post else requests.get(url, params=params, headers=head, timeout=12)
            if r.ok:
                return r.json()
            if r.status_code not in (403, 429, 503):
                return None
        except (requests.RequestException, ValueError) as e:
            log.debug("%s: %s", host, e)
            return None
        if not turn:
            time.sleep(2)
    log.info("  %s is busy, skipped", host)
    return None


def _plain(text: str) -> str:
    text = re.sub(r"[\(\[].*?[\)\]]|\s[-–]\s.*$|\b(feat|ft)\.?\s.*$", " ", text or "", flags=re.I)
    return re.sub(r"[\W_]+", " ", text).strip().lower()


def _version(title: str) -> set[str]:
    """The words that make it another version: {'kraedt', 'remix'}. Extended and radio edits count as the same song."""
    mix = metadata.split_mix(title)[1].lower()
    for m in re.findall(r"[\(\[]([^\)\]]*)[\)\]]", title.lower()):
        if OTHER.search(m):
            mix += " " + m
    return set(re.findall(r"\w+", mix)) - PLAIN


def _artists(text: str) -> list[str]:
    return [x for x in (_plain(p) for p in re.split(r",|&|\bx\b|\bvs\.?\b|\bfeat\.?\b|\bft\.?\b|/|;", text or "", flags=re.I)) if x]


def fits(artist: str, title: str, duration: float, found: dict) -> float:
    """0 = another song, up to about 100 = surely this one."""
    a, b = _plain(title), _plain(found["title"])
    name = fuzz.token_sort_ratio(a, b) if a and b else 0
    mine, theirs = _artists(artist), _artists(found["artist"])
    who = max((fuzz.token_sort_ratio(x, y) for x in mine for y in theirs), default=0)
    if name < 88 or who < 85 or _version(title) != _version(found["title"]):
        return 0.0
    score = (name + who) / 2
    if duration and found.get("duration"):
        off = abs(duration - found["duration"])
        score += 0 if off <= 4 else -min(25.0, off / 4)
    elif duration:
        score -= 10                                          # can't be checked: one that can goes first
    if metadata.split_mix(title)[1].lower() != metadata.split_mix(found["title"])[1].lower():
        score -= 2
    mixed = found.get("mixed") or (MIXES.search(found.get("album") or "") and not MIXES.search(title))
    return score - 12 * bool(mixed)                          # a compilation or DJ mix isn't the song's album


def _itunes(cfg, artist, title):
    d = _ask("https://itunes.apple.com/search", cfg, 3.1, term=f"{artist} {_plain(title) or title}", entity="song", limit=15) or {}
    for x in d.get("results", []):
        yield {"source": "iTunes", "artist": x.get("artistName", ""), "title": x.get("trackName", ""), "duration": x.get("trackTimeMillis", 0) / 1000,
               "album": re.sub(r"\s+- (Single|EP)$", "", x.get("collectionName", "")), "date": x.get("releaseDate", "")[:10], "genre": x.get("primaryGenreName", ""),
               "cover": x.get("artworkUrl100", "").replace("100x100bb", "1400x1400bb"), "mixed": "various" in x.get("collectionArtistName", "").lower()}


def _deezer(cfg, artist, title):
    d = _ask("https://api.deezer.com/search", cfg, 0.15, q=f'artist:"{artist}" track:"{_plain(title) or title}"', limit=10) or {}
    for x in d.get("data", []):
        yield {"source": "Deezer", "artist": x["artist"]["name"], "title": x["title"], "duration": x.get("duration", 0), "album": x["album"]["title"],
               "cover": x["album"].get("cover_xl") or "", "isrc": x.get("isrc", ""), "id": x["id"], "album_id": x["album"]["id"]}


def _deezer_more(cfg, found: dict) -> None:
    album = _ask(f"https://api.deezer.com/album/{found['album_id']}", cfg, 0.15) or {}
    found["date"], found["label"] = album.get("release_date", ""), album.get("label", "")
    found["mixed"] = album.get("record_type") == "compile"
    found["genre"] = next((g["name"] for g in album.get("genres", {}).get("data", [])), "")


def _musicbrainz(cfg, artist, title):
    safe = [re.sub(r'["\\]', " ", x) for x in (_plain(title) or title, artist)]
    d = _ask("https://musicbrainz.org/ws/2/recording", cfg, 1.1, query=f'recording:"{safe[0]}" AND artist:"{safe[1]}"', fmt="json", limit=10) or {}
    for x in d.get("recordings", []):
        rel = sorted(x.get("releases", []), key=lambda r: (r.get("status") != "Official", r.get("date") or "9999"))
        yield {"source": "MusicBrainz", "artist": "".join(a.get("name", "") + a.get("joinphrase", "") for a in x.get("artist-credit", [])), "title": x["title"],
               "duration": (x.get("length") or 0) / 1000, "album": rel[0]["title"] if rel else "", "date": rel[0].get("date", "") if rel else "",
               "recording_id": x["id"], "release_id": rel[0]["id"] if rel else ""}


# ---- for songs the big ones don't know ---

def bandcamp(cfg, artist, title):
    d = _ask("https://bandcamp.com/api/bcsearch_public_api/1/autocomplete_elastic", cfg, 1,
             post={"search_text": f"{artist} {_plain(title) or title}", "search_filter": "t", "full_page": False, "fan_id": None}) or {}
    for x in (d.get("auto") or {}).get("results", []):
        name, band = x.get("name") or "", x.get("band_name") or ""
        if " - " in name:                                # a label's page: "Artist - Title"
            left, right = name.split(" - ", 1)
            if any(fuzz.token_sort_ratio(y, z) >= 85 for y in _artists(artist) for z in _artists(left)):
                band, name = left, right
        yield {"source": "Bandcamp", "artist": band, "title": name, "album": x.get("album_name") or "", "url": x.get("item_url_path") or "",
               "cover": re.sub(r"_\d+\.jpg$", "_10.jpg", x.get("img") or "")}


def _bandcamp_more(cfg, found: dict) -> None:
    try:
        x = json.loads(run([which("yt-dlp", cfg["tools"].get("yt_dlp")), "-J", "--no-warnings", "--no-playlist", found["url"]], timeout=45).stdout)
    except Exception as e:  # noqa: BLE001
        log.debug("bandcamp page: %s", e)
        return
    found["duration"] = x.get("duration") or 0
    found["date"] = _day(x.get("release_date") or x.get("upload_date"))


def _discogs(cfg, artist, title):
    d = dbtags.discogs(cfg, artist, _plain(title) or title)
    if d.get("title"):                                   # the search itself already asked for this artist and track
        yield {"source": "Discogs", "artist": artist, "title": title, "album": d["title"], "date": str(d.get("year") or ""), "label": d.get("label", ""),
               "genre": next(iter(d.get("styles") or d.get("genres") or []), "")}


def _day(text) -> str:
    return f"{text[:4]}-{text[4:6]}-{text[6:8]}" if re.fullmatch(r"\d{8}", text or "") else ""


def yt_search(cfg, kind: str, words: str, flat: bool = False) -> list[dict]:
    """`flat`: names, uploaders and lengths only, in a second or two instead of ten."""
    exe = which("yt-dlp", cfg["tools"].get("yt_dlp"))
    if not exe:
        return []
    out = run([exe, "-J", "--no-warnings", "--ignore-errors", *(["--flat-playlist"] if flat else []), f"{kind}:{words}"], timeout=75, check=False).stdout
    return [x for x in (json.loads(out).get("entries") or []) if x] if out.strip() else []


def from_upload(x: dict, artist: str, source: str) -> dict:
    """An upload's title is often "Artist - Title"; otherwise the uploader is the artist."""
    from .resolve import split_artist_title
    who, name = split_artist_title(x.get("track") or x.get("title") or "")
    by = x.get("artist") or who or re.sub(r"\s+- Topic$", "", x.get("uploader") or x.get("channel") or "")
    return {"source": source, "artist": by, "title": name, "duration": x.get("duration") or 0, "album": x.get("album") or "",
            "date": _day(x.get("release_date") or (x.get("upload_date") if source == "SoundCloud" else "")) or str(x.get("release_year") or ""),
            "genre": x.get("genre") or "", "cover": x.get("thumbnail") or "" if source == "SoundCloud" else ""}


def _soundcloud(cfg, artist, title):
    yield from (from_upload(x, artist, "SoundCloud") for x in yt_search(cfg, "scsearch5", f"{artist} {_plain(title) or title}"))


def _youtube(cfg, artist, title):
    yield from (from_upload(x, artist, "YouTube") for x in yt_search(cfg, "ytsearch4", f"{artist} {title}"))


def find(cfg, artist: str, title: str, duration: float = 0.0) -> dict:
    """What the services know about this song, or {}. The best match decides, the others fill in what it doesn't have."""
    if not title:
        return {}
    if not artist and " - " in title:
        artist, title = (x.strip() for x in title.split(" - ", 1))
    if not artist:
        return {}
    best = []
    for service in (_itunes, _deezer, _musicbrainz, _discogs, bandcamp, _soundcloud, _youtube):
        if service in (bandcamp, _soundcloud, _youtube) and any(f.get("album") and f.get("date") for _, f in best):
            break                                        # known already, the slower ones aren't needed
        try:
            rated = sorted(((fits(artist, title, duration, f), -i, f) for i, f in enumerate(service(cfg, _artists(artist)[0], title))), key=lambda x: x[:2], reverse=True)
        except Exception as e:  # noqa: BLE001
            log.debug("%s: %s", service.__name__, e)
            continue
        if rated and rated[0][0] >= 78:
            score, _, f = rated[0]
            if f.get("album_id"):
                _deezer_more(cfg, f)
                score -= 12 * bool(f.get("mixed"))
            elif f.get("url"):
                _bandcamp_more(cfg, f)
                score = fits(artist, title, duration, f) or score
            elif f.get("release_id") and not any(x.get("label") for _, x in best):
                f["label"] = dbtags.release_info(cfg, f["release_id"]).get("label", "")
            best.append((score, f))
    best.sort(key=lambda x: -x[0])
    for _, f in best:                                        # "... September 9 2022" didn't come out in 2021, whatever the service says
        if f.get("date") and max(re.findall(r"\b(?:19|20)\d\d\b", f.get("album") or ""), default="") > f["date"][:4]:
            f["date"] = ""
    out: dict = {}
    for _, f in best:
        same = not out or fuzz.token_sort_ratio(_plain(f.get("album", "")), _plain(out.get("album", ""))) >= 85
        for k in ("artist", "title", "album", "date", "label", "isrc", "genre", "cover", "recording_id"):
            if f.get(k) and not out.get(k) and (same or k not in ("date", "label")):     # the label of another album is no help
                out[k] = f[k]
    if out:
        out["sources"] = [f["source"] for _, f in best]
        out["year"] = out.get("date", "")[:4]
    return out
