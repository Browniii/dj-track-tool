"""Data structures shared by analysis and exporters (stored as JSON)."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Optional


@dataclass
class GridMarker:
    """Start of a constant-tempo stretch of the beatgrid."""
    time: float          # seconds
    bpm: float
    beat_index: int      # index of this beat counted from the first grid beat
    bar_beat: int = 1    # 1..meter: position of this beat in its bar
    meter: int = 4


@dataclass
class Section:
    start: float
    end: float
    label: str           # e.g. "Intro", "Chorus 2", "Phrase 3"
    key: str = ""        # musical notation, e.g. "Am", "F#"
    key_strength: float = 0.0
    energy: float = 0.0  # 0..1 relative to the rest of the track
    is_drop: bool = False


@dataclass
class KeyRegion:
    start: float
    end: float
    key: str
    strength: float = 0.0


@dataclass
class Analysis:
    path: str
    duration: float
    sample_rate: int = 44100
    artist: str = ""
    title: str = ""
    bpm: float = 0.0                 # main tempo (longest region)
    bpm_min: float = 0.0
    bpm_max: float = 0.0
    variable_tempo: bool = False
    grid: list[GridMarker] = field(default_factory=list)
    beats: list[float] = field(default_factory=list)
    downbeats: list[float] = field(default_factory=list)
    sections: list[Section] = field(default_factory=list)
    key: str = ""                    # main key, musical notation
    key_strength: float = 0.0
    key_regions: list[KeyRegion] = field(default_factory=list)
    genres: list[str] = field(default_factory=list)
    moods: list[str] = field(default_factory=list)
    styles_ml: dict = field(default_factory=dict)     # raw model scores
    moods_ml: dict = field(default_factory=dict)
    db_tags: dict = field(default_factory=dict)       # {"musicbrainz": [...], "lastfm": [...], "discogs": [...]}
    identity: dict = field(default_factory=dict)      # mbid, isrc, source link, verification report
    energy_level: str = ""           # Low | Medium | High
    energy_score: float = 0.0
    loudness: dict = field(default_factory=dict)      # lufs, true_peak_db, lra, rg_gain_db, rg_peak
    meta: dict = field(default_factory=dict)          # cleaned artist/title/mix/remixer/album/year/label/...
    backends: dict = field(default_factory=dict)      # which tool produced each field
    tempo: dict = field(default_factory=dict)         # one: share of beats one tempo explains, chosen: share the grid explains, sure
    quality: dict = field(default_factory=dict)       # lossless, kbps, score, fake (None = not checked)
    edits: dict = field(default_factory=dict)         # what the user changed in the app, see edits.py
    version: int = 5

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "Analysis":
        d = dict(d)
        d["grid"] = [GridMarker(**g) for g in d.get("grid", [])]
        d["sections"] = [Section(**s) for s in d.get("sections", [])]
        d["key_regions"] = [KeyRegion(**k) for k in d.get("key_regions", [])]
        known = cls.__dataclass_fields__.keys()
        return cls(**{k: v for k, v in d.items() if k in known})

    @property
    def drops(self) -> list["Section"]:
        return [s for s in self.sections if s.is_drop]

    def key_at(self, t: float) -> str:
        for r in self.key_regions:
            if r.start <= t < r.end:
                return r.key
        return self.key

    def bpm_at(self, t: float) -> float:
        bpm = self.bpm
        for m in self.grid:
            if m.time <= t + 1e-6:
                bpm = m.bpm
        return bpm


@dataclass
class Reference:
    """What the user asked for, resolved from a link or a text query."""
    query: str
    artist: str = ""
    title: str = ""
    duration: Optional[float] = None
    isrc: str = ""
    source_url: str = ""
    audio_url: str = ""              # something yt-dlp can download to compare fingerprints
    album: str = ""
    cover_url: str = ""              # official artwork from the link, if it has one
    facts: dict = field(default_factory=dict)         # album, date, label, genre: only what the site says about the release
    how: str = ""                    # how the name was found: link | database | sound | ai | guess
    formats: list = field(default_factory=list)       # what yt-dlp offers for the link itself
