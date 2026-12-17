"""Configuration: config.yaml next to the project, merged over defaults."""
from __future__ import annotations

import copy
import os
from pathlib import Path

import yaml

PROJECT_DIR = Path(__file__).resolve().parent.parent

DEFAULTS: dict = {
    "library_dir": "~/djtool-data",        # analysis cache, temp downloads, logs
    "music_dir": "",                        # where verified tracks are moved (required for `get`)
    "file_name_format": "{artist} - {title}",

    "soulseek": {
        "username": "",
        "password": "",
        "sockseek_path": "",                 # leave empty to use the one setup installed
        "preferred_formats": ["flac", "wav", "aiff", "mp3"],
        "lossless_only": True,               # never take an MP3, not even as a last resort
        "link_fallback": True,               # no lossless copy anywhere: take the audio of the link itself and say so
        "min_bitrate": 320,                  # for lossy files, when lossless_only is off
        "length_tolerance": 3,               # seconds
        "max_candidates": 8,                 # how many results to try before giving up
        "search_timeout": 30,
        "prefer_extended": True,             # prefer "Extended Mix"/"Original Mix" over radio edits
    },

    "sources": {                             # portable fallback lossless downloaders (Qobuz, Tidal, Deezer, Amazon)
        "enabled": True,
        "dir": "",                           # empty = ./sources next to config.yaml
        "order": [],                         # source ids in priority order; empty = all available
        "services": ["Qobuz", "Tidal", "Deezer", "Amazon Music"],
        "quality": "cd",                     # cd (16-bit, works on all DJ decks) | hires | best | default
        "max_candidates": 8,
        "timeout": 900,
    },

    "verify": {
        "require_fingerprint_match": True,   # reject if AcoustID/reference fingerprint disagrees
        "min_reference_similarity": 0.70,    # 0..1, compare against the source link's audio
        "max_duration_diff": 4.0,            # seconds vs the link's duration (if extended not wanted)
        "min_spectrum_score": 95,            # fakeflac-go score below this = suspicious transcode
        "keep_reference_audio": False,
    },

    "analysis": {
        "load": "light",                     # light: at most half of the processor, at low priority | full: as fast as it can
        "beats": "beat_this",                # beat_this | allin1
        "sections": "allin1",                # allin1 | phrases
        "phrase_bars": 16,                   # used when sections = phrases
        "key_profile": "edma",               # essentia KeyExtractor profile: edma, bgate, temperley, krumhansl...
        "min_key_region_bars": 8,            # ignore key changes shorter than this
        "key_change_min_strength": 0.55,     # how sure the detector must be to accept a key change
        "round_bpm": True,                   # snap 127.98 -> 128.00 when the grid still fits
        "bpm_range": [100, 200],             # half or double the BPM to land in here
        "genre_ml": True,
        "mood_ml": True,
        "genre_threshold": 0.15,
        "max_genres": 4,
        "max_moods": 4,
        "device": "auto",                    # auto = graphics card for sections if there is one, or cpu
    },

    "energy": {
        "high": 0.60,                        # score >= this -> High
        "low": 0.35,                         # score < this -> Low, otherwise Medium
        "drop_min_bass_jump_db": 4.0,        # bass must jump this much vs the 2 bars before
        "drop_min_gap_bars": 16,             # at least this far apart
        "rename_drops": True,                # call drop sections "Drop 1", "Drop 2"...
    },

    "metadata": {
        "enabled": True,                     # tidy titles, find mix/remixer, fill album/year/label/catalog/ISRC
        "write_title_artist": True,          # also rewrite title/artist tags with the cleaned versions
        "rename_downloads": True,            # rename files fetched with `get` to the clean name
        "rename_files": False,               # also rename files you analyze yourself
        "file_name_format": "{artist} - {title}",   # {title} already includes the mix, e.g. "Song (Extended Mix)"
    },

    "databases": {
        "acoustid_key": "",                  # free: https://acoustid.org/new-application
        "lastfm_key": "",                    # free: https://www.last.fm/api/account/create
        "discogs_token": "",                 # free: https://www.discogs.com/settings/developers
        "jamendo_id": "",                    # free: https://devportal.jamendo.com (lossless files artists give away)
        "ai_lookup": True,                   # unclear titles: ask Gemini (needs a key) or Claude (needs Claude Code, logged in)
        "gemini_key": "",                    # free: https://aistudio.google.com/apikey
        "gemini_model": "gemini-3.8-flash",
        "ai_model": "haiku",
        "user_agent": "DJTrackTool/0.1 ( https://github.com/ )",
    },

    "tags": {
        "key_notation": "camelot",           # camelot | openkey | musical
        "bpm_decimals": 0,                   # TBPM is an integer in most software
        "write_genre": True,
        "write_mood": True,
        "comment_format": "{energy} | {keys} | {sections}",
        "grouping_format": "{energy} Energy",    # Grouping column; e.g. "{energy} Energy | {moods}"
        "write_energy": True,                # ENERGY tag + grouping
        "write_replaygain": True,            # ReplayGain 2.0 tags (volume levels)
        "replace_cues": False,               # true = replace your own Serato cue points too
        "overwrite_existing": True,
        "cover_art": True,                   # embed official artwork when the file has none
        "replace_cover_art": False,          # also replace artwork that's already there
    },

    "export": {
        "targets": ["tags", "serato", "rekordbox", "traktor"],   # add "engine" to update Engine DJ
        "cue_names": "{label} {key}",
        "hot_cues": True,                    # also put the first 8 sections on hot cues
        "rekordbox_xml": "~/djtool-data/exports/rekordbox.xml",
        "traktor_nml": "~/djtool-data/exports/traktor.nml",
        "engine_library": "",                # e.g. /mnt/c/Users/me/Music/Engine Library
    },

    "tools": {                               # optional explicit paths
        "ffmpeg": "", "ffprobe": "", "fpcalc": "", "fakeflac": "",
        "yt_dlp": "", "spotdl": "", "allin1": "",
    },
}


def _merge(base: dict, over: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


class Config(dict):
    """Dict with attribute access for top-level sections."""

    def __getattr__(self, item):
        try:
            return self[item]
        except KeyError as e:
            raise AttributeError(item) from e

    def path(self, key: str, section: str | None = None) -> Path:
        from .util import to_local_path
        val = self[section][key] if section else self[key]
        return Path(os.path.expanduser(to_local_path(str(val))))

    @property
    def library(self) -> Path:
        p = self.path("library_dir")
        p.mkdir(parents=True, exist_ok=True)
        return p


def find() -> Path | None:
    """The config file in use, or None when there isn't one yet."""
    for c in (Path(os.environ.get("DJTOOL_CONFIG", "")), PROJECT_DIR / "config.yaml",
              Path.home() / ".config" / "djtool" / "config.yaml"):
        if c.is_file():
            return c
    return None


def load(path: str | Path | None = None) -> Config:
    c = Path(path) if path else find()
    data: dict = {}
    if c and c.is_file():
        data = yaml.safe_load(c.read_text(encoding="utf-8")) or {}
    a = data.get("analysis")
    if isinstance(a, dict) and a.get("bpm_range") == [70, 180]:      # the old default, copied into every config.yaml
        del a["bpm_range"]
    return Config(_merge(DEFAULTS, data))
