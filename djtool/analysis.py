"""Full analysis of one file: grid, sections, keys, genre, mood, database tags."""
from __future__ import annotations

import shutil
import tempfile
from collections import Counter
from concurrent.futures import Future, ThreadPoolExecutor, TimeoutError as NotYet
from pathlib import Path

import numpy as np

from . import backends as B
from . import dbtags, edits, energy, loudness, metadata
from . import keys as K
from .models import Analysis, KeyRegion, Section
from .probe import probe, to_wav
from .tempo import bar_lines, build_grid
from .tempo_search import onsets
from .verify import quality
from .util import Cancelled, check_cancelled, file_id, log, progress, read_json, write_json

LABELS = {"intro": "Intro", "outro": "Outro", "break": "Break", "bridge": "Bridge",
          "inst": "Inst", "solo": "Solo", "verse": "Verse", "chorus": "Chorus"}


def store_path(cfg, path: Path) -> Path:
    return cfg.library / "analysis" / f"{file_id(path)}.json"


def load_stored(cfg, path: Path) -> Analysis | None:
    d = read_json(store_path(cfg, path))
    return Analysis.from_dict(d) if d else None


def all_stored(cfg) -> list[Analysis]:
    out = []
    for f in sorted((cfg.library / "analysis").glob("*.json")):
        d = read_json(f)
        if d and Path(d["path"]).exists():
            out.append(Analysis.from_dict(d))
    return out


# ------------------------------------------------------------- sections ---

def _snap(t: float, bars: np.ndarray) -> float:
    """The nearest bar line of the grid."""
    return float(bars[int(np.argmin(np.abs(bars - t)))]) if len(bars) else t


def sections_from_allin1(segments: list[dict], bars, duration: float) -> list[Section]:
    """Sections always start on a bar line, so cues and loops set there are in time."""
    db = np.asarray(bars)
    beat_len = float(np.median(np.diff(db))) / 4 if len(db) > 2 else 0.5
    out: list[Section] = []
    counts: Counter = Counter()
    for seg in segments:
        lab = seg.get("label", "")
        if lab in ("start", "end"):
            continue
        s = _snap(float(seg["start"]), db)
        e = _snap(float(seg["end"]), db)
        if e - s < beat_len * 8 - 0.01 and out:       # shorter than 2 bars: merge into previous
            out[-1].end = round(max(e, out[-1].end), 3)
            continue
        if e <= s:
            continue
        name = LABELS.get(lab, lab.title() or "Part")
        counts[name] += 1
        out.append(Section(start=round(s, 3), end=round(e, 3), label=name))
    # number repeated labels: Chorus 1, Chorus 2...
    totals = Counter(s.label for s in out)
    seen: Counter = Counter()
    for s in out:
        if totals[s.label] > 1:
            seen[s.label] += 1
            s.label = f"{s.label} {seen[s.label]}"
    if out:
        out[-1].end = max(out[-1].end, duration)
    return out


def sections_from_phrases(downbeats: list[float], duration: float, bars: int, first: float = 0.0) -> list[Section]:
    """Blocks of `bars` bars, counted from the first beat (`first`), not from silence before it."""
    db = list(downbeats)
    if not db:
        return [Section(0.0, duration, "Track")]
    counted = [d for d in db if d >= first - 0.05] or db
    starts = sorted({round(s, 3) for s in [db[0], *counted[bars::bars]]})
    ends = starts[1:] + [duration]
    return [Section(s, e, f"Phrase {i + 1}") for i, (s, e) in enumerate(zip(starts, ends))]


# ------------------------------------------------------------------- keys ---

def smooth_keys(sections: list[Section], global_key: str, global_strength: float,
                min_strength: float, min_region_s: float) -> list[KeyRegion]:
    """Only accept a section key that differs from the track key when the detector
    is confident and the new key lasts long enough. Relative major/minor flips
    (8A <-> 8B) need extra confidence because detectors confuse them often."""
    for s in sections:
        if not s.key or s.key == global_key:
            s.key = s.key or global_key
            continue
        need = min_strength + (0.12 if K.same_camelot_number(s.key, global_key) else 0.0)
        if s.key_strength < need:
            s.key = global_key
    regions: list[KeyRegion] = []
    for s in sections:
        if regions and regions[-1].key == s.key:
            regions[-1].end = s.end
            regions[-1].strength = max(regions[-1].strength, s.key_strength)
        else:
            regions.append(KeyRegion(s.start, s.end, s.key, s.key_strength))
    # drop regions that are too short: give them to the longer neighbour
    changed = True
    while changed and len(regions) > 1:
        changed = False
        for i, r in enumerate(regions):
            if r.key != global_key and (r.end - r.start) < min_region_s:
                nb = regions[i - 1] if i > 0 else regions[i + 1]
                for s in sections:
                    if r.start <= s.start < r.end:
                        s.key = nb.key
                if i > 0:
                    regions[i - 1].end = r.end
                else:
                    regions[i + 1].start = r.start
                regions.pop(i)
                changed = True
                break
    # re-merge neighbours that now share a key
    merged: list[KeyRegion] = []
    for r in regions:
        if merged and merged[-1].key == r.key:
            merged[-1].end = r.end
        else:
            merged.append(r)
    return merged


# ------------------------------------------------------------------- main ---

def _result(f: Future):
    """Wait for a step that runs in the background, but notice when the job is stopped."""
    while True:
        check_cancelled()
        try:
            return f.result(timeout=0.3)
        except NotYet:
            if f.done():                                 # the step itself timed out
                raise


def analyze(path: Path, cfg, identity: dict | None = None, artist: str = "", title: str = "",
            force: bool = False) -> Analysis:
    path = Path(path)
    if not force:
        old = load_stored(cfg, path)
        if old and old.grid and old.version >= Analysis.version:
            log.info("Already analyzed: %s (use --force to redo)", path.name)
            return old
    a = cfg["analysis"]
    info = probe(path, cfg)
    res = Analysis(path=str(path), duration=info.duration, sample_rate=info.sample_rate,
                   artist=artist or info.tags.get("artist", ""), title=title or info.tags.get("title", ""),
                   identity=dict(identity or {}))
    work = Path(tempfile.mkdtemp(prefix="djtool-"))
    # the slow steps run side by side; Essentia stays on one thread
    side = ThreadPoolExecutor(4)
    try:
        wav = to_wav(path, work / "track.wav", sr=44100, cfg=cfg, half=True)

        known = side.submit(dbtags.collect, cfg, res.artist, res.title, res.identity.get("recording_id", ""), res.identity.get("isrc", ""), info.duration)
        loud = side.submit(loudness.measure, path, cfg)
        real = side.submit(quality, path, info, cfg)
        essentia = B.has_essentia()
        want = a["sections"] == "allin1"
        helper = side.submit(B.sections.find, wav, cfg, want, a["beats"])
        tags_ml = B.listener.submit(B.ml_tags, wav, cfg) if essentia else None
        log.info("  beats%s", " and sections" if want else "")
        progress("sections" if want else "beats")
        allin = _result(helper)
        if not allin.get("beats"):
            if B.has_beat_this():
                progress("beats")
                allin.update(B.beats_beat_this(wav, cfg), beats_by="beat_this")
            else:
                allin = B.sections.find(wav, cfg, want, "allin1")
        if not allin.get("beats"):
            raise RuntimeError("No beats found (is Beat This! or All-In-One installed?)")
        audio = read_mono(wav)
        beats, downbeats = allin["beats"], allin["downbeats"]
        res.backends["beats"] = allin["beats_by"]

        markers, summ = build_grid(beats, downbeats, a["bpm_range"], a["round_bpm"],
                                   hits=onsets(audio * 1.414, 44100), frames=allin.get("frames"))
        res.grid, res.beats = markers, [round(b, 4) for b in summ.get("beats", beats)]
        res.downbeats = [round(float(d), 4) for d in (bar_lines(markers, info.duration) if markers else downbeats)]
        res.bpm, res.bpm_min, res.bpm_max = summ["bpm"], summ["bpm_min"], summ["bpm_max"]
        res.variable_tempo, res.tempo = summ["variable"], summ.get("confidence", {})
        log.info("  tempo: %.2f BPM%s", res.bpm,
                 f" (varies {res.bpm_min:.1f}-{res.bpm_max:.1f}, {len(markers)} markers)" if res.variable_tempo else "")
        if res.tempo:
            log.info("  one tempo explains %.0f%% of the beats, this grid %.0f%%%s", res.tempo["one"] * 100, res.tempo["chosen"] * 100,
                     "" if res.tempo["sure"] else " - not sure, check it by ear")

        if allin.get("segments"):
            res.sections = sections_from_allin1(allin["segments"], res.downbeats, info.duration)
            res.backends["sections"] = "allin1"
        else:
            res.sections = sections_from_phrases(res.downbeats, info.duration, a["phrase_bars"],
                                                 markers[0].time if markers else 0.0)
            res.backends["sections"] = "phrases"

        # energy per section + drops (also names plain phrases: Intro/Build/Drop/Break/Outro)
        try:
            rms_db, bass_db, fps = energy.frame_features(audio, 44100)
            e = cfg["energy"]
            bar = 240.0 / res.bpm if res.bpm else 2.0
            times = energy.find_drop_times(res.downbeats, rms_db, bass_db, fps,
                                           e["drop_min_bass_jump_db"], e["drop_min_gap_bars"])
            drops = energy.apply_drops(res.sections, times, bar)
            energy.section_energy(res.sections, rms_db, bass_db, fps)
            energy.label_sections(res.sections, drops, res.backends["sections"] == "phrases", e["rename_drops"])
            if drops:
                log.info("  drops: %s", ", ".join(_mmss(res.sections[i].start) for i in drops))
        except Exception as ex:  # noqa: BLE001
            log.warning("  section energy failed: %s", ex)

        # keys
        if essentia:
            progress("genre")
            try:
                res.styles_ml, res.moods_ml = _result(tags_ml)
                if res.styles_ml:
                    res.backends["genre"] = "essentia:discogs-effnet"
            except Exception as e:  # noqa: BLE001
                log.warning("  genre/mood models failed: %s", e)
            progress("key")
            found = _result(B.listener.submit(B.keys_of, wav, [(s.start, s.end) for s in res.sections], a["key_profile"]))
            res.key, res.key_strength = found[0]
            for s, (s.key, s.key_strength) in zip(res.sections, found[1:]):
                pass
            bar_s = 240.0 / res.bpm if res.bpm else 2.0
            res.key_regions = smooth_keys(res.sections, res.key, res.key_strength,
                                          a.get("key_change_min_strength", 0.55),
                                          a["min_key_region_bars"] * bar_s)
            res.backends["key"] = f"essentia:{a['key_profile']}"
            ks = " -> ".join(f"{K.to_camelot(r.key)}" for r in res.key_regions)
            log.info("  key: %s (%s)%s", res.key, K.to_camelot(res.key),
                     f"  changes: {ks}" if len(res.key_regions) > 1 else "")
        else:
            log.warning("  Essentia not installed: no key/genre/mood (run setup in WSL)")
        progress("loudness")
        try:
            res.loudness = _result(loud)
            log.info("  loudness: %.1f LUFS, peak %.1f dBTP", res.loudness["lufs"], res.loudness["true_peak_db"])
        except Exception as ex:  # noqa: BLE001
            log.warning("  loudness failed: %s", ex)
        try:
            res.quality = _result(real)
            if res.quality["fake"]:
                log.warning("  quality: only %s%% of the sound is there, probably a fake lossless file", res.quality["score"])
        except Exception as ex:  # noqa: BLE001
            log.warning("  quality check failed: %s", ex)
        progress("metadata")
        try:
            res.db_tags = _result(known)
        except Cancelled:
            raise
        except Exception as ex:  # noqa: BLE001
            log.warning("  database lookup failed: %s", ex)
    except Cancelled:
        B.sections.close()
        B.listener.close()                               # don't wait minutes for a step nobody needs anymore
        raise
    finally:
        side.shutdown(cancel_futures=True)
        shutil.rmtree(work, ignore_errors=True)

    res.energy_level, res.energy_score = energy.track_level(res.moods_ml, res.bpm, res.loudness.get("lufs"),
                                                            cfg["energy"])
    log.info("  energy: %s", res.energy_level)

    ident = res.identity
    mb = res.db_tags.get("musicbrainz", {})
    res.artist = res.artist or mb.get("artist", "")
    res.title = res.title or mb.get("title", "")

    # clean metadata
    m = cfg["metadata"]
    if m["enabled"]:
        try:
            metadata.enrich_release(cfg, res.db_tags)
        except Exception as ex:  # noqa: BLE001
            log.warning("  release lookup failed: %s", ex)
        trust = bool(ident.get("fresh") or ident.get("verify"))                # fresh download -> database/link values win
        res.meta = metadata.build(info.tags, artist, title, res.db_tags, path,
                                  mix_hint=ident.get("mix", ""), trust_db=trust, facts=ident.get("facts"))
        res.artist, res.title = res.meta["artist"] or res.artist, res.meta["title"] or res.title
        log.info("  metadata: %s - %s%s", res.artist, res.title,
                 "".join(f" | {res.meta[k]}" for k in ("label", "year") if res.meta.get(k)))
    res.genres, res.moods = merge_tags(res, cfg)
    if before := load_stored(cfg, path):
        edits.again(res, before.edits)                   # what the user typed always wins
    if m["enabled"] and (m["rename_files"] or (trust and m["rename_downloads"])):
        path = rename(path, res, cfg)
    log.info("  genre: %s | mood: %s", ", ".join(res.genres) or "-", ", ".join(res.moods) or "-")
    write_json(store_path(cfg, path), res.to_dict(), indent=None)
    for line in timeline(res, cfg["tags"]["key_notation"]):
        log.info(line)
    return res


def read_mono(wav: Path) -> np.ndarray:
    """The half-volume WAV of an analysis -> mono float32 at full volume."""
    import wave
    with wave.open(str(wav), "rb") as w:
        ch, n = w.getnchannels(), w.getnframes()
        data = np.frombuffer(w.readframes(n), dtype=np.int16).astype(np.float32) / 16384.0
    return data.reshape(-1, ch).mean(axis=1) if ch > 1 else data


def _mmss(t: float) -> str:
    return f"{int(t // 60)}:{int(t % 60):02d}"


def rename(path: Path, res: Analysis, cfg) -> Path:
    """Rename the file to the cleaned name; moves its saved analysis too."""
    new = path.with_name(metadata.file_name(res.meta, cfg["metadata"]["file_name_format"]) + path.suffix.lower())
    if new == path:
        return path
    if new.exists():
        log.info("  not renamed: %s already exists", new.name)
        return path
    old_store = store_path(cfg, path)
    from . import originals
    before = originals.store(cfg, path)
    path.rename(new)
    if before.exists() and not originals.store(cfg, new).exists():
        before.rename(originals.store(cfg, new))
    if old_store.exists():
        old_store.unlink()
    res.path = str(new)
    log.info("  renamed to: %s", new.name)
    return new


def timeline(a: Analysis, notation: str = "camelot") -> list[str]:
    """Readable overview: one line per section with key and an energy bar."""
    head = f"  {a.artist} - {a.title}" if a.artist else f"  {Path(a.path).stem}"
    bpm = f"{a.bpm_min:.0f}-{a.bpm_max:.0f} BPM" if a.variable_tempo else f"{a.bpm:.0f} BPM"
    keys = " > ".join(K.format_key(r.key, notation) for r in a.key_regions) or K.format_key(a.key, notation)
    info = [bpm, keys, f"Energy {a.energy_level}" if a.energy_level else "",
            f"{a.loudness['lufs']:.1f} LUFS" if a.loudness.get("lufs") is not None else ""]
    lines = [head, "  " + " | ".join(x for x in info if x)]
    from .tempo import section_bpm
    for s in a.sections:
        lo, hi = section_bpm(a.grid, s.start, s.end)
        at = f"{lo:.0f}-{hi:.0f}" if round(lo) != round(hi) else f"{lo:.0f}"
        bar = "#" * max(1, round(s.energy * 10))
        mark = "  <-- DROP" if s.is_drop else ""
        lines.append(f"    {_mmss(s.start):>6}  {s.label:<12} {at:<8} {K.format_key(s.key or a.key, notation):<4} {bar:<10}{mark}")
    return lines


def merge_tags(res: Analysis, cfg) -> tuple[list[str], list[str]]:
    a = cfg["analysis"]
    genres, moods = dbtags.split_genre_mood(res.db_tags)
    # model styles look like "Electronic---Deep House": keep the style part
    for style, score in sorted(res.styles_ml.items(), key=lambda x: -x[1]):
        if score < a["genre_threshold"] or len(genres) >= a["max_genres"]:
            break
        name = style.split("---")[-1]
        if name.lower() not in {g.lower() for g in genres}:
            genres.append(name)
    for mood, score in sorted(res.moods_ml.items(), key=lambda x: -x[1]):
        if len(moods) >= a["max_moods"]:
            break
        if score >= 0.6 or (mood not in ("happy", "sad", "relaxed", "aggressive", "party", "danceable")
                            and score >= 0.1):
            name = mood.replace("_", " ").title()
            if name.lower() not in {m.lower() for m in moods}:
                moods.append(name)
    return genres[: a["max_genres"]], moods[: a["max_moods"]]
