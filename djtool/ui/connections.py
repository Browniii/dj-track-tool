"""The Test buttons in Setup: does this login or key work? Returns (works, one sentence). Keys never end up in a log."""
from __future__ import annotations

import copy

import requests

NO_KEY = (("iTunes", "https://itunes.apple.com/search?term=love&entity=song&limit=1"), ("Deezer", "https://api.deezer.com/search?q=love&limit=1"),
          ("MusicBrainz", "https://musicbrainz.org/ws/2/artist?query=love&limit=1&fmt=json"), ("Bandcamp", "https://bandcamp.com/"),
          ("Internet Archive", "https://archive.org/advancedsearch.php?q=love&rows=1&output=json"))


def _get(cfg, url: str, **kw) -> requests.Response:
    return requests.get(url, timeout=15, headers={"User-Agent": cfg["databases"]["user_agent"], **kw.pop("headers", {})}, **kw)


def _acoustid(cfg, key):
    d = _get(cfg, "https://api.acoustid.org/v2/lookup", params={"client": key, "trackid": "9ff43b6a-4f16-427c-93c2-92307ca505e0", "format": "json"}).json()
    return (False, "AcoustID doesn't know this key.") if (d.get("error") or {}).get("code") == 4 else (True, "Works.")


def _lastfm(cfg, key):
    d = _get(cfg, "https://ws.audioscrobbler.com/2.0/", params={"method": "chart.gettoptags", "limit": 1, "api_key": key, "format": "json"}).json()
    return (False, "Last.fm doesn't accept this key.") if d.get("error") else (True, "Works.")


def _discogs(cfg, key):
    r = _get(cfg, "https://api.discogs.com/oauth/identity", headers={"Authorization": f"Discogs token={key}"})
    return (True, "Works.") if r.ok else (False, "Discogs doesn't accept this token.")


def _soulseek(cfg, _):
    from .. import soulseek
    from ..models import Reference
    try:
        soulseek.search(Reference(query="love", artist="", title="love"), cfg)
    except RuntimeError as e:
        return False, str(e)
    return True, "Works."


def _online(cfg, _):
    down = []
    for name, url in NO_KEY:
        try:
            if _get(cfg, url).status_code >= 400:
                down.append(name)
        except requests.RequestException:
            down.append(name)
    return (False, f"No answer from {', '.join(down)}. The others fill in.") if down else (True, "All of them answer.")


TESTS = {"acoustid": (_acoustid, "databases.acoustid_key"), "lastfm": (_lastfm, "databases.lastfm_key"), "discogs": (_discogs, "databases.discogs_token"),
         "soulseek": (_soulseek, "soulseek.password"), "online": (_online, "")}


def test(cfg, service: str, typed: dict) -> dict:
    """`typed`: what's in the fields but not saved yet."""
    if service not in TESTS:
        raise ValueError("Unknown service.")
    run, secret = TESTS[service]
    cfg = copy.deepcopy(cfg)
    for k in ("soulseek.username", "soulseek.password", "databases.acoustid_key", "databases.lastfm_key", "databases.discogs_token"):
        if isinstance(typed.get(k), str) and typed[k].strip():
            part, name = k.split(".")
            cfg[part][name] = typed[k].strip()
    key = ""
    if secret:
        part, name = secret.split(".")
        key = cfg[part][name]
        if not key:
            return {"ok": False, "text": "Fill it in first."}
    try:
        ok, text = run(cfg, key)
    except (requests.RequestException, ValueError):      # its text could contain the address, and that has the key in it
        ok, text = False, "No answer. Check your internet connection and try again."
    return {"ok": ok, "text": text}
