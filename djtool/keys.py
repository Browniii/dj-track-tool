"""Musical key notation: musical (Am), Camelot (8A), Open Key (1m), Traktor ids."""
from __future__ import annotations

import re

PITCHES = ["C", "Db", "D", "Eb", "E", "F", "F#", "G", "Ab", "A", "Bb", "B"]
_ALIASES = {"C#": "Db", "D#": "Eb", "Gb": "F#", "G#": "Ab", "A#": "Bb",
            "Cb": "B", "Fb": "E", "E#": "F", "B#": "C"}

# Camelot numbers by pitch class. Major = "B", minor = "A".
_CAMELOT_MAJOR = {"C": 8, "G": 9, "D": 10, "A": 11, "E": 12, "B": 1, "F#": 2,
                  "Db": 3, "Ab": 4, "Eb": 5, "Bb": 6, "F": 7}
_CAMELOT_MINOR = {"A": 8, "E": 9, "B": 10, "F#": 11, "Db": 12, "Ab": 1, "Eb": 2,
                  "Bb": 3, "F": 4, "C": 5, "G": 6, "D": 7}


def normalize(tonic: str, scale: str = "major") -> str:
    """('C#', 'minor') -> 'Dbm'.  Returns '' for unknown input."""
    tonic = tonic.strip()
    tonic = _ALIASES.get(tonic, tonic)
    if tonic not in PITCHES:
        return ""
    return tonic + ("m" if scale.lower().startswith("min") else "")


def parse(key: str) -> tuple[str, bool] | None:
    """'Am' / 'A minor' / 'F#' / '8A' / '1m' -> (tonic, is_minor)."""
    if not key:
        return None
    k = key.strip()
    m = re.fullmatch(r"(\d{1,2})([ABab])", k)
    if m:  # Camelot
        n, minor = int(m.group(1)), m.group(2).upper() == "A"
        table = _CAMELOT_MINOR if minor else _CAMELOT_MAJOR
        for tonic, num in table.items():
            if num == n:
                return tonic, minor
        return None
    m = re.fullmatch(r"(\d{1,2})([dmDM])", k)
    if m:  # Open Key
        cam = (int(m.group(1)) + 6) % 12 + 1
        return parse(f"{cam}{'A' if m.group(2).lower() == 'm' else 'B'}")
    m = re.fullmatch(r"([A-Ga-g][#b]?)\s*(m|min|minor|maj|major)?", k)
    if m:
        tonic = m.group(1)[0].upper() + m.group(1)[1:]
        tonic = _ALIASES.get(tonic, tonic)
        if tonic not in PITCHES:
            return None
        return tonic, (m.group(2) or "").lower() in ("m", "min", "minor")
    return None


def to_camelot(key: str) -> str:
    p = parse(key)
    if not p:
        return ""
    tonic, minor = p
    return f"{(_CAMELOT_MINOR if minor else _CAMELOT_MAJOR)[tonic]}{'A' if minor else 'B'}"


def to_openkey(key: str) -> str:
    cam = to_camelot(key)
    if not cam:
        return ""
    n = (int(cam[:-1]) - 7) % 12 or 12
    return f"{n}{'m' if cam[-1] == 'A' else 'd'}"


def to_musical(key: str) -> str:
    p = parse(key)
    return (p[0] + ("m" if p[1] else "")) if p else ""


def format_key(key: str, notation: str) -> str:
    notation = notation.lower()
    if notation == "camelot":
        return to_camelot(key)
    if notation in ("openkey", "open_key"):
        return to_openkey(key)
    return to_musical(key)


def traktor_key_value(key: str) -> int | None:
    """Traktor MUSICAL_KEY VALUE: 0-11 = C..B major, 12-23 = Cm..Bm."""
    p = parse(key)
    if not p:
        return None
    return PITCHES.index(p[0]) + (12 if p[1] else 0)


def same_camelot_number(a: str, b: str) -> bool:
    """True for relative major/minor pairs (8A/8B) — a common detector mix-up."""
    ca, cb = to_camelot(a), to_camelot(b)
    return bool(ca and cb and ca[:-1] == cb[:-1])
