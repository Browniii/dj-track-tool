"""Reads and changes config.yaml for the Settings page. Comments in the file are kept."""
from __future__ import annotations

import shutil
from pathlib import Path

from ruamel.yaml import YAML

from .. import config as C

SECRET = {"soulseek.password", "databases.acoustid_key", "databases.lastfm_key", "databases.discogs_token", "databases.gemini_key", "databases.jamendo_id"}
CHOICES = {
    "tags.key_notation": ["camelot", "openkey", "musical"],
    "analysis.sections": ["allin1", "phrases"],
    "analysis.device": ["auto", "cpu"],
    "analysis.load": ["light", "full"],
    "sources.quality": ["cd", "hires", "best", "default"],
}
# every setting the page may change, with its type
FIELDS: dict[str, type] = {
    "music_dir": str,
    "soulseek.username": str, "soulseek.password": str,
    "soulseek.prefer_extended": bool, "soulseek.lossless_only": bool, "soulseek.min_bitrate": int,
    "sources.enabled": bool, "sources.dir": str, "sources.quality": str,
    "databases.acoustid_key": str, "databases.lastfm_key": str, "databases.discogs_token": str,
    "databases.gemini_key": str, "databases.jamendo_id": str, "soulseek.link_fallback": bool, "analysis.load": str,
    "databases.ai_lookup": bool,
    "tags.key_notation": str, "tags.write_replaygain": bool, "tags.cover_art": bool,
    "analysis.sections": str, "analysis.device": str,
    "metadata.rename_files": bool,
    "export.targets": list, "export.rekordbox_xml": str, "export.traktor_nml": str, "export.engine_library": str,
}
TARGETS = ["tags", "serato", "rekordbox", "traktor", "engine"]


def _dig(d: dict, key: str):
    for part in key.split("."):
        d = d[part]
    return d


def config_file(path=None) -> Path:
    if path:
        return Path(path)
    return C.find() or C.PROJECT_DIR / "config.yaml"


def read(path=None) -> dict:
    """Current values. Secrets are never sent to the page, only whether they're filled in."""
    cfg = C.load(path)
    values = {k: _dig(cfg, k) for k in FIELDS}
    return {"values": {k: ("" if k in SECRET else v) for k, v in values.items()},
            "filled": {k: bool(values[k]) for k in SECRET}, "choices": CHOICES, "targets": TARGETS}


def _coerce(key: str, value):
    kind = FIELDS[key]
    if kind is bool:
        if not isinstance(value, bool):
            raise ValueError(f"{key} must be on or off")
    elif kind is int:
        value = int(value)
    elif kind is list:
        if not isinstance(value, list) or any(v not in TARGETS for v in value):
            raise ValueError(f"Unknown entry in {key}")
    else:
        if not isinstance(value, str) or "\n" in value:
            raise ValueError(f"{key} must be one line of text")
        value = value.strip()
        if key in CHOICES and value not in CHOICES[key]:
            raise ValueError(f"{key} must be one of {', '.join(CHOICES[key])}")
    return value


def write(changes: dict, path=None) -> None:
    unknown = set(changes) - set(FIELDS)
    if unknown:
        raise ValueError(f"Unknown setting: {', '.join(sorted(unknown))}")
    clean = {k: _coerce(k, v) for k, v in changes.items()}
    f = config_file(path)
    if not f.exists():
        f.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(C.PROJECT_DIR / "config.example.yaml", f)
    yaml = YAML()
    yaml.preserve_quotes = True
    yaml.width = 4096
    data = yaml.load(f.read_text(encoding="utf-8")) or {}
    for key, value in clean.items():
        *parents, last = key.split(".")
        node = data
        for p in parents:
            if not isinstance(node.get(p), dict):
                node[p] = {}
            node = node[p]
        if isinstance(value, list) and hasattr(node.get(last), "fa"):
            node[last][:] = value               # keeps the [a, b] style and the comment behind it
        else:
            node[last] = value
    tmp = f.with_suffix(".yaml.tmp")
    with tmp.open("w", encoding="utf-8", newline="\n") as fh:
        yaml.dump(data, fh)
    tmp.replace(f)
