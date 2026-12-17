"""Genre/mood tags from well-known databases: MusicBrainz, Last.fm, Discogs."""
from __future__ import annotations

import time

import requests

from .util import log

MB = "https://musicbrainz.org/ws/2"
MOOD_WORDS = {
    "chill", "chillout", "relaxing", "calm", "mellow", "dreamy", "atmospheric", "dark", "moody",
    "melancholic", "melancholy", "sad", "happy", "uplifting", "euphoric", "energetic", "aggressive",
    "angry", "romantic", "sexy", "groovy", "funky", "emotional", "epic", "hypnotic", "deep",
    "feel good", "party", "summer", "nostalgic", "haunting", "upbeat", "soulful", "sensual",
}
JUNK = {"seen live", "favorites", "favourite", "favorite", "my favorite", "love", "awesome",
        "beautiful", "cool", "albums i own", "spotify", "under 2000 listeners"}

_last_mb = 0.0


def _mb_get(url: str, params: dict, ua: str) -> dict | None:
    global _last_mb
    wait = 1.1 - (time.time() - _last_mb)      # MusicBrainz asks for max 1 request/second
    if wait > 0:
        time.sleep(wait)
    _last_mb = time.time()
    try:
        r = requests.get(url, params={**params, "fmt": "json"}, headers={"User-Agent": ua}, timeout=20)
        return r.json() if r.ok else None
    except requests.RequestException as e:
        log.warning("MusicBrainz: %s", e)
        return None


def musicbrainz(cfg, recording_id: str = "", isrc: str = "") -> dict:
    ua = cfg["databases"]["user_agent"]
    if not recording_id and isrc:
        d = _mb_get(f"{MB}/isrc/{isrc}", {}, ua)
        recs = (d or {}).get("recordings") or []
        recording_id = recs[0]["id"] if recs else ""
    if not recording_id:
        return {}
    d = _mb_get(f"{MB}/recording/{recording_id}", {"inc": "genres+tags+artist-credits+isrcs+releases"}, ua) or {}
    # official releases first (for cover art)
    rels = sorted(d.get("releases", []), key=lambda r: (r.get("status") != "Official", r.get("date") or "9999"))
    genres = [g["name"] for g in sorted(d.get("genres", []), key=lambda g: -g.get("count", 0))]
    tags = [t["name"] for t in sorted(d.get("tags", []), key=lambda t: -t.get("count", 0))]
    artist = "".join(a.get("name", "") + a.get("joinphrase", "") for a in d.get("artist-credit", []))
    return {"recording_id": recording_id, "title": d.get("title", ""), "artist": artist,
            "genres": genres, "tags": tags, "isrcs": d.get("isrcs", []),
            "releases": [r["id"] for r in rels]}


def release_info(cfg, release_id: str) -> dict:
    """Album title, date, label and catalog number of a MusicBrainz release."""
    d = _mb_get(f"{MB}/release/{release_id}", {"inc": "labels"}, cfg["databases"]["user_agent"]) or {}
    li = next((x for x in d.get("label-info", []) if x.get("label")), {})
    return {"id": release_id, "title": d.get("title", ""), "date": d.get("date", ""),
            "label": (li.get("label") or {}).get("name", ""), "catno": li.get("catalog-number") or ""}


def lastfm(cfg, artist: str, title: str) -> list[tuple[str, int]]:
    key = cfg["databases"].get("lastfm_key")
    if not key or not title:
        return []
    try:
        r = requests.get("https://ws.audioscrobbler.com/2.0/", timeout=20, params={
            "method": "track.gettoptags", "artist": artist, "track": title,
            "api_key": key, "autocorrect": 1, "format": "json"})
        tags = r.json().get("toptags", {}).get("tag", [])
    except (requests.RequestException, ValueError) as e:
        log.warning("Last.fm: %s", e)
        return []
    return [(t["name"].lower(), int(t.get("count", 0))) for t in tags
            if int(t.get("count", 0)) >= 10 and t["name"].lower() not in JUNK]


def discogs(cfg, artist: str, title: str) -> dict:
    token = cfg["databases"].get("discogs_token")
    if not token or not title:
        return {}
    try:
        r = requests.get("https://api.discogs.com/database/search", timeout=20,
                         headers={"User-Agent": cfg["databases"]["user_agent"]},
                         params={"artist": artist, "track": title, "type": "release",
                                 "per_page": 5, "token": token})
        res = r.json().get("results", [])
    except (requests.RequestException, ValueError) as e:
        log.warning("Discogs: %s", e)
        return {}
    styles, genres = {}, {}
    for i, rel in enumerate(res):                   # earlier results weigh more
        for s in rel.get("style", []):
            styles[s] = styles.get(s, 0) + (5 - i)
        for g in rel.get("genre", []):
            genres[g] = genres.get(g, 0) + (5 - i)
    return {"styles": sorted(styles, key=styles.get, reverse=True),
            "genres": sorted(genres, key=genres.get, reverse=True),
            "label": (res[0].get("label") or [""])[0] if res else "",
            "year": res[0].get("year", "") if res else "",
            "catno": res[0].get("catno", "") if res else "",
            "title": (res[0].get("title", "").split(" - ", 1)[-1]) if res else ""}


def collect(cfg, artist: str, title: str, recording_id: str = "", isrc: str = "", duration: float = 0.0) -> dict:
    from . import online
    out: dict = {}
    if found := online.find(cfg, artist, title, duration):
        out["online"] = found
        recording_id, isrc = recording_id or found.get("recording_id", ""), isrc or found.get("isrc", "")
    mb = musicbrainz(cfg, recording_id, isrc)
    if mb:
        out["musicbrainz"] = mb
    lf = lastfm(cfg, artist or mb.get("artist", ""), title or mb.get("title", ""))
    if lf:
        out["lastfm"] = [t for t, _ in lf]
    dc = discogs(cfg, artist or mb.get("artist", ""), title or mb.get("title", ""))
    if dc:
        out["discogs"] = dc
    return out


def split_genre_mood(db: dict) -> tuple[list[str], list[str]]:
    """Merge database tags into (genres, moods), most trusted source first."""
    genres: list[str] = []
    moods: list[str] = []

    def add(lst, item):
        item = item.strip()
        if item and item.lower() not in {x.lower() for x in lst}:
            lst.append(item.title() if item.islower() else item)

    for s in db.get("discogs", {}).get("styles", []):
        add(genres, s)
    for g in db.get("musicbrainz", {}).get("genres", []):
        add(genres, g)
    for t in db.get("lastfm", []) + db.get("musicbrainz", {}).get("tags", []):
        (add(moods, t) if t.lower() in MOOD_WORDS else None)
    for t in db.get("lastfm", []):
        if t.lower() not in MOOD_WORDS and len(genres) < 6 and not any(ch.isdigit() for ch in t):
            add(genres, t)
    return genres, moods
