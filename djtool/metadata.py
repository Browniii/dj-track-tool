"""Clean metadata: tidy titles, find the mix name and remixer, and fill in
album / year / label / catalog number / ISRC from MusicBrainz and Discogs."""
from __future__ import annotations

import re
from pathlib import Path

from . import dbtags

MIX_WORDS = r"(mix|remix|edit|version|dub|vip|rework|bootleg|refix|flip|remaster(ed)?|instrumental|acapella|re-?edit)"
_BRACKET = re.compile(r"[\(\[]([^\)\]]*?\b" + MIX_WORDS + r"\b[^\)\]]*)[\)\]]", re.I)
_JUNK = re.compile(
    r"[\(\[]\s*(official\s*(music\s*)?(video|audio|visualizer|lyric video)|lyrics?|hd|hq|4k|"
    r"free\s*(download|dl)|out now|premiere|visuali[sz]er|explicit|clean|audio)\s*[\)\]]", re.I)
_URL = re.compile(r"\b(https?://\S+|www\.\S+|\S+\.(com|net|org|ru|io)\b)", re.I)
_TRACKNO = re.compile(r"^\s*(\d{1,3}|[A-D]\d)\s*[-._)\s]\s*")
_FEAT_BRACKET = re.compile(r"\s*[\(\[]\s*(ft\.?|feat\.?|featuring)\s+([^\)\]]+)[\)\]]", re.I)
_FEAT = re.compile(r"\s+(ft\.?|feat\.?|featuring)\s+", re.I)
NON_REMIXER = {"original", "extended", "radio", "club", "dub", "vip", "instrumental", "album", "single",
               "short", "long", "main", "clean", "dirty", "acapella", "edit", "mix", "remastered", "remaster"}


def tidy(text: str) -> str:
    if not text:
        return ""
    t = text.replace("_", " ")
    t = _JUNK.sub(" ", t)
    t = _URL.sub(" ", t)
    t = re.sub(r"\s*-\s*copy$", "", t, flags=re.I)
    t = _FEAT_BRACKET.sub(r" feat. \2", t)          # "(feat. X)" -> "feat. X"
    t = _FEAT.sub(" feat. ", t)                     # ft / ft. / featuring -> feat.
    t = re.sub(r"\s{2,}", " ", t).strip(" -–")
    return t


def split_mix(title: str) -> tuple[str, str, str]:
    """'Glue (Bicep Extended Remix)' -> ('Glue', 'Bicep Extended Remix', 'Bicep')."""
    title = tidy(title)
    mixes = list(_BRACKET.finditer(title))
    if not mixes:
        m = re.search(r"\s+-\s+([^-]*\b" + MIX_WORDS + r"\b[^-]*)$", title, re.I)   # "Song - X Remix"
        if not m:
            return title, "", ""
        base, mix = title[:m.start()].strip(), m.group(1).strip()
    else:
        m = mixes[-1]
        base, mix = (title[:m.start()] + title[m.end():]).strip(), m.group(1).strip()
    mix = " ".join(w if w.isupper() and len(w) > 1 else w[:1].upper() + w[1:] for w in mix.split())
    remixer = ""
    rm = re.match(r"(.+?)\s+(extended\s+|club\s+|dub\s+)?(remix|edit|rework|bootleg|refix|flip|re-?edit|vip)\b", mix, re.I)
    if rm and rm.group(1).strip().lower() not in NON_REMIXER:
        remixer = rm.group(1).strip()
    return base, mix, remixer


def from_filename(path: Path) -> tuple[str, str]:
    stem = _TRACKNO.sub("", Path(path).stem)
    for sep in (" - ", " – ", " — "):
        if sep in stem:
            a, t = stem.split(sep, 1)
            return tidy(a), tidy(t)
    return "", tidy(stem)


def build(existing: dict, ref_artist: str, ref_title: str, db: dict, path: Path,
          mix_hint: str = "", trust_db: bool = False, facts: dict | None = None) -> dict:
    """Pick the best value for each field. `existing` = current tags (lowercase keys).
    For fresh downloads (trust_db) MusicBrainz/link values win over whatever tags
    the uploader left; for your own files, existing tags are kept and only gaps filled."""
    mb, dc, on = db.get("musicbrainz", {}), db.get("discogs", {}), db.get("online", {})
    rel = mb.get("release", {})
    fa, ft = from_filename(path)

    def first(*vals):
        return next((v for v in vals if v), "")

    if trust_db:
        artist = first(mb.get("artist"), ref_artist, existing.get("artist"), fa)
        title_raw = first(ref_title, mb.get("title"), existing.get("title"), ft)
    else:
        artist = first(existing.get("artist"), ref_artist, mb.get("artist"), fa)
        title_raw = first(existing.get("title"), ref_title, mb.get("title"), ft)
    base, mix, remixer = split_mix(title_raw)
    if mix_hint and not mix:
        _, mix, remixer = split_mix(f"x ({mix_hint})")
    if not mix:                                   # the actual file name often says which version it is
        _, mix, remixer = split_mix(ft)
    title = f"{base} ({mix})" if mix else base
    facts = facts or {}                           # what the link's own page says about the release
    own = {} if trust_db else existing            # your own files keep what they have, only gaps are filled
    date = first(own.get("date"), own.get("year"), facts.get("date"), on.get("date"), rel.get("date"), str(dc.get("year") or ""), existing.get("date"), existing.get("year"))
    out = {
        "artist": tidy(artist), "title": title, "mix": mix,
        "remixer": first(remixer, existing.get("remixer"), existing.get("mixartist")),
        "album": first(own.get("album"), facts.get("album"), on.get("album"), rel.get("title"), dc.get("title"),
                       existing.get("album")),
        "date": date[:10], "year": date[:4],
        "label": first(own.get("label"), own.get("publisher"), own.get("organization"), facts.get("label"), on.get("label"), rel.get("label"), dc.get("label"), existing.get("label"),
                       existing.get("publisher"), existing.get("organization")),
        "catalog": first(own.get("catalognumber"), rel.get("catno"), dc.get("catno"), existing.get("catalognumber")),
        "isrc": first(existing.get("isrc"), on.get("isrc"), (mb.get("isrcs") or [""])[0]),
    }
    return {k: v.strip() if isinstance(v, str) else v for k, v in out.items()}


def file_name(meta: dict, fmt: str) -> str:
    from .util import safe_name
    name = fmt.format(artist=meta.get("artist") or "Unknown", title=meta.get("title") or "Untitled",
                      mix=meta.get("mix", ""), label=meta.get("label", ""), year=meta.get("year", ""))
    name = re.sub(r"\(\s*\)", "", name)
    return safe_name(" ".join(name.split()))


def enrich_release(cfg, db: dict) -> None:
    """Add label/date/catalog of the first official MusicBrainz release."""
    mb = db.get("musicbrainz")
    if mb and mb.get("releases") and "release" not in mb:
        mb["release"] = dbtags.release_info(cfg, mb["releases"][0])
