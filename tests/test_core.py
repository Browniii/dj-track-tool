"""Tests for the parts this project implements itself (no network, no ML)."""
import os
import struct
import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from djtool import keys as K  # noqa: E402
from djtool.models import Analysis, GridMarker, Section  # noqa: E402
from djtool.tempo import beat_lines, beats_between, build_grid, effective_bpm, shares, with_bpm  # noqa: E402


# ------------------------------------------------------------------- keys ---

@pytest.mark.parametrize("key,cam,ok,trk", [
    ("C", "8B", "1d", 0), ("Am", "8A", "1m", 21), ("F#m", "11A", "4m", 18),
    ("Db", "3B", "8d", 1), ("Ebm", "2A", "7m", 15), ("F", "7B", "12d", 5), ("Dm", "7A", "12m", 14),
])
def test_key_notations(key, cam, ok, trk):
    assert K.to_camelot(key) == cam
    assert K.to_openkey(key) == ok
    assert K.traktor_key_value(key) == trk
    assert K.to_musical(cam) == key
    assert K.to_musical(ok) == key


def test_key_aliases():
    assert K.normalize("C#", "minor") == "Dbm"
    assert K.normalize("A#", "major") == "Bb"
    assert K.to_camelot("G# minor") == "1A"
    assert K.same_camelot_number("Am", "C")


# ------------------------------------------------------------------ tempo ---

def make_beats(segments, jitter=0.004, seed=0):
    """segments: [(bpm, n_beats)] -> beat times and downbeats (4/4)."""
    rng = np.random.default_rng(seed)
    t, beats = 0.37, []
    for bpm, n in segments:
        for _ in range(n):
            beats.append(t)
            t += 60.0 / bpm
    beats = np.array(beats) + rng.normal(0, jitter, len(beats))
    return beats, beats[::4]


def test_constant_tempo_rounds_to_integer():
    beats, db = make_beats([(127.98, 400)])
    grid, s = build_grid(beats, db)
    assert len(grid) == 1
    assert grid[0].bpm == 128.0
    assert not s["variable"]
    assert grid[0].bar_beat == 1


def test_tempo_change_detected():
    beats, db = make_beats([(128, 128), (140, 128)])
    grid, s = build_grid(beats, db)
    assert s["variable"]
    assert len(grid) == 2
    assert abs(grid[0].bpm - 128) < 0.2 and abs(grid[1].bpm - 140) < 0.2
    change_time = beats[128]
    assert abs(grid[1].time - change_time) < 60 / 128 * 4 + 0.05    # within a bar
    assert grid[1].bar_beat == 1                                     # moved onto a downbeat


def test_half_tempo_is_doubled():
    beats, db = make_beats([(64, 200)])
    grid, s = build_grid(beats, db, bpm_range=(70, 180))
    assert abs(s["bpm"] - 128) < 0.3


def test_drifting_tempo_gets_bar_markers():
    # live drummer: tempo creeps from 118 to 126 over the track
    bpms = np.linspace(118, 126, 256)
    t, beats = 0.2, []
    for b in bpms:
        beats.append(t)
        t += 60 / b
    beats = np.array(beats)
    grid, s = build_grid(beats, beats[::4])
    assert len(grid) > 5
    assert s["bpm_min"] < 120 and s["bpm_max"] > 124


def test_double_time_part_is_its_own_bpm():
    """Half a song counted at 130, half at 260: the beats stay in place, the BPM changes."""
    beats, db = make_beats([(130, 100), (260, 160), (130, 100)], jitter=0)
    grid, s = build_grid(beats, db)
    part = shares(grid, beats[-1])
    assert s["variable"] and sorted(round(b) for b, x in part if x > 0.05) == [130, 260]
    lines = beat_lines(grid, beats[-1])
    assert np.mean(np.abs(lines[:, None] - beats[None]).min(0) < 0.02) > 0.97


def test_drift_around_the_edge_of_the_range():
    beats = 0.3 + np.cumsum(60 / np.linspace(97.5, 103, 300))       # doubled, a part below 100 would show as 196
    _, s = build_grid(beats, beats[::4])
    assert s["bpm_max"] / s["bpm_min"] < 1.1


def test_starts_at_the_first_beat():
    beats, db = make_beats([(150, 200)], jitter=0)
    grid, _ = build_grid(beats + 5.123, db + 5.123)
    assert len(grid) == 1 and abs(grid[0].time - 5.123 - beats[0]) < 0.006


def test_small_tempos_are_grouped_by_share():
    grid = [GridMarker(0, 160, 0), GridMarker(90, 128, 240), GridMarker(90 + 13 * 60 / 128, 160, 253)]
    part = shares(grid, 200)
    assert [round(b) for b, _ in part] == [160, 128] and abs(part[1][1] - 0.0305) < 1e-3 and abs(sum(s for _, s in part) - 1) < 1e-3


def test_typed_bpm():
    grid = [GridMarker(0.5, 160, 0), GridMarker(0.5 + 101 * 60 / 160, 128, 101)]
    half = with_bpm(grid, 80, 60)                               # 101 beats: the odd one keeps its own length
    assert [round(effective_bpm(half, k)) for k in range(len(half))] == [80, 160, 64] and half[-1].time == grid[1].time
    assert [round(m.bpm) for m in with_bpm(grid, 320, 60)] == [320, 256]
    with pytest.raises(ValueError):
        with_bpm(grid, 150, 60)
    assert [(m.time, m.bpm) for m in with_bpm(grid[:1], 161.5, 120)] == [(0.5, 161.5)]


def test_effective_bpm_lands_on_next_marker():
    beats, db = make_beats([(128, 64), (100, 64)], jitter=0)
    grid, _ = build_grid(beats, db)
    for k in range(len(grid) - 1):
        n = beats_between(grid, k)
        t = grid[k].time + n * 60 / effective_bpm(grid, k)
        assert abs(t - grid[k + 1].time) < 1e-6


# ----------------------------------------------------------- key smoothing ---

def test_key_smoothing_ignores_weak_and_short_changes():
    from djtool.analysis import smooth_keys
    secs = [Section(0, 30, "Intro", "Am", 0.8), Section(30, 60, "Verse", "C", 0.6),     # relative minor flip, weak
            Section(60, 62, "Break", "Em", 0.9),                                          # too short
            Section(62, 120, "Chorus", "Bm", 0.85), Section(120, 180, "Outro", "Bm", 0.8)]
    regions = smooth_keys(secs, "Am", 0.7, 0.55, 15)
    assert [r.key for r in regions] == ["Am", "Bm"]
    assert regions[1].start == 60 or regions[1].start == 62


# ------------------------------------------------------------------ serato ---

def _analysis(grid, sections=None):
    return Analysis(path="x.mp3", duration=240, bpm=grid[0].bpm, grid=grid, key="Am",
                    sections=sections or [Section(0, 30, "Intro", "Am"), Section(30, 240, "Chorus 1", "Am")])


def test_serato_beatgrid_layout():
    pytest.importorskip("mutagen")
    from djtool.exporters.serato import beatgrid_bytes
    g = [GridMarker(0.5, 128.0, 0), GridMarker(30.5, 140.0, 64)]
    b = beatgrid_bytes(_analysis(g))
    assert b[:2] == b"\x01\x00"
    assert struct.unpack(">I", b[2:6])[0] == 2
    pos, nbeats = struct.unpack(">fI", b[6:14])
    assert abs(pos - 0.5) < 1e-6 and nbeats == 64
    pos2, bpm2 = struct.unpack(">ff", b[14:22])
    assert abs(pos2 - 30.5) < 1e-5 and abs(bpm2 - 140) < 1e-4
    assert len(b) == 23


def test_serato_markers2_roundtrip():
    pytest.importorskip("mutagen")
    import base64
    from djtool.exporters.serato import markers2_geob, markers2_payload, vorbis_value
    payload = markers2_payload([(0, 12.345, (0xCC, 0, 0), "Drop 8A")])
    geob = markers2_geob(payload)
    assert geob[:2] == b"\x01\x01" and len(geob) >= 470
    b64 = geob[2:].rstrip(b"\x00").replace(b"\n", b"")
    raw = base64.b64decode(b64 + b"=" * (-len(b64) % 4))
    assert raw.startswith(b"\x01\x01COLOR\x00")
    i = raw.index(b"CUE\x00") + 4
    (ln,) = struct.unpack(">I", raw[i:i + 4])
    cue = raw[i + 4:i + 4 + ln]
    assert cue[1] == 0 and struct.unpack(">I", cue[2:6])[0] == 12345
    assert cue[7:10] == b"\xcc\x00\x00" and cue[12:].rstrip(b"\x00") == b"Drop 8A"
    # FLAC wrapper
    v = vorbis_value("Serato BeatGrid", b"\x01\x00")
    raw = base64.b64decode(v.replace("\n", "") + "=" * (-len(v.replace("\n", "")) % 4))
    assert raw == b"application/octet-stream\x00\x00Serato BeatGrid\x00\x01\x00"


# ------------------------------------------------------------------ engine ---

def test_engine_blob_roundtrip():
    from djtool.exporters.engine import (decode_beatdata, decode_quickcues, encode_beatdata,
                                         encode_quickcues, grid_markers)
    g = [GridMarker(0.5, 128.0, 0), GridMarker(30.5, 140.0, 64)]
    a = _analysis(g)
    markers = grid_markers(a, 44100.0)
    assert markers[0]["number_of_beats"] == 64 and markers[-1]["number_of_beats"] == 0
    assert markers[1]["beat_number"] == 64
    d = {"sample_rate": 44100.0, "samples": 240 * 44100.0, "is_set": 1,
         "default": markers, "adjusted": markers, "extra": b""}
    back = decode_beatdata(encode_beatdata(d))
    assert back["adjusted"] == markers and back["sample_rate"] == 44100.0
    q = {"cues": [{"label": "Intro 8A", "sample_offset": 22050.0, "argb": (255, 0, 136, 204)}] +
         [{"label": "", "sample_offset": -1.0, "argb": (0, 0, 0, 0)}] * 7,
         "adjusted_main": 100.0, "is_adjusted": 0, "default_main": 100.0, "extra": b""}
    assert decode_quickcues(encode_quickcues(q)) == q


# ------------------------------------------------------------ traktor/rb ---

def test_traktor_location():
    from djtool.exporters.traktor import _location, _primary_key
    loc = _location(r"D:\Music\DJ\Artist - Song.flac")
    assert loc == {"DIR": "/:Music/:DJ/:", "FILE": "Artist - Song.flac", "VOLUME": "D:", "VOLUMEID": "D:"}
    assert _primary_key(r"D:\Music\DJ\Artist - Song.flac") == "D:/:Music/:DJ/:Artist - Song.flac"


@pytest.mark.skipif(os.name == "nt", reason="WSL paths only exist on Linux")
def test_sections_always_start_on_a_bar():
    from djtool.analysis import sections_from_allin1, sections_from_phrases
    from djtool.tempo import bar_lines
    beats, db = make_beats([(126.0, 600)])
    grid, _ = build_grid(beats, db)
    end = float(beats[-1]) + 3
    bars = bar_lines(grid, end)
    assert bars[0] < 60 / 126 * 4 and end - bars[-1] <= 60 / 126 * 4 + 0.01
    raw = [0, 14.7, 46.1, 47.0, 93.3, 170.9, end]                      # 46.1-47.0 is too short to be a section
    segs = [{"start": a, "end": b, "label": "verse"} for a, b in zip(raw, raw[1:])]
    for secs in (sections_from_allin1(segs, bars, end), sections_from_phrases(bars, end, 16, grid[0].time)):
        assert all(np.min(np.abs(bars - s.start)) < 0.002 for s in secs)
        assert all(a.end == b.start for a, b in zip(secs, secs[1:])) and secs[-1].end == end
        assert all(s.end - s.start > 3.7 for s in secs)


def test_steady_grid_survives_a_bad_breakdown():
    """The tracker drifts off and adds beats in the middle; one tempo still explains the track."""
    beats, db = make_beats([(140.0, 480)])
    mid = beats[200:260] + np.linspace(0, 0.2, 60)
    messy = np.sort(np.concatenate([beats[:200], mid, beats[260:], mid[::4] + 0.1]))
    hits = np.zeros(int(beats[-1] * 1000) + 500)                  # the sound itself goes on steadily
    hits[np.round(beats * 1000).astype(int)] = 1
    grid, s = build_grid(messy, db, hits=hits)
    assert len(grid) == 1 and s["bpm"] == 140.0
    assert abs((grid[0].time - beats[0] + 0.2) % (60 / 140) - 0.2) < 0.01


def test_tempo_jump_gives_two_parts():
    beats, db = make_beats([(128.0, 160), (140.0, 160)])
    grid, s = build_grid(beats, db)
    assert [m.bpm for m in grid if m.bpm in (128.0, 140.0)] == [128.0, 140.0] and len(grid) <= 3
    assert s["variable"] and s["confidence"]["one"] < 0.8 < s["confidence"]["chosen"]


def test_windows_path_conversion():
    from djtool.util import to_local_path, to_windows_path
    assert to_windows_path("/mnt/d/Music/a b.mp3") == r"D:\Music\a b.mp3"
    assert to_local_path(r"D:\Music\a b.mp3") == "/mnt/d/Music/a b.mp3"


# ----------------------------------------------------------- fingerprints ---

def test_fingerprint_similarity():
    pytest.importorskip("rapidfuzz")
    from djtool.verify import fingerprint_similarity
    rng = np.random.default_rng(1)
    a = rng.integers(0, 2**32, 600, dtype=np.uint64).astype(np.uint32)
    noisy = a.copy()
    flip = rng.integers(0, 32, 600)
    mask = (rng.random(600) < 0.5).astype(np.uint32) << flip.astype(np.uint32)
    noisy ^= mask                                         # ~1 bit error in half the frames
    longer = np.concatenate([rng.integers(0, 2**32, 300, dtype=np.uint64).astype(np.uint32), noisy])
    other = rng.integers(0, 2**32, 900, dtype=np.uint64).astype(np.uint32)
    assert fingerprint_similarity(a[:200], longer) > 0.95   # found at offset 300 (extended intro)
    assert fingerprint_similarity(a[:200], other) < 0.62


def test_candidate_parsing_and_ranking():
    pytest.importorskip("rapidfuzz")
    from djtool import config
    from djtool.models import Reference
    from djtool.soulseek import parse_candidates, rank
    js = """[{"Username": "u1", "Files": [
               {"Filename": "@@a\\\\Music\\\\Artist - Song (Radio Edit).mp3", "BitRate": 320, "Length": 180},
               {"Filename": "@@a\\\\Music\\\\Artist - Song (Extended Mix).flac", "Length": 360}]},
             {"Username": "u2", "Filename": "@@b\\\\x\\\\Artist - Song.mp3", "BitRate": 128, "Length": 181}]"""
    cands = parse_candidates(js)
    assert len(cands) == 3
    cfg = config.load("/nonexistent.yaml")
    ranked = rank(cands, Reference(query="", artist="Artist", title="Song", duration=180), cfg)
    assert ranked[0].ext == "flac" and "extended" in ranked[0].filename.lower()
    assert ranked[-1].bitrate == 128
    assert ranked[0].link == "slsk://u1/@@a/Music/Artist - Song (Extended Mix).flac"


@pytest.mark.parametrize("indent", [None, 2])
def test_sockseek_3_json(indent):
    """Exact shape Sockseek 3.1 prints for --print json-all."""
    import json

    from djtool.soulseek import parse_candidates
    def result(user, name, **extra):
        return {"User": {"Username": user, "UploadSpeed": 1.5, "HasFreeUploadSlot": True},
                "File": {"Length": 245, "Filename": name, "Size": 31000000, **extra}}
    text = json.dumps([result("dj_one", "@@music\\A - B.flac", SampleRate=44100, BitDepth=16),
                       result("dj_two", "x\\A - B.mp3", Bitrate=320)], indent=indent)
    got = parse_candidates(text)
    assert [(c.username, c.ext, c.length, c.bitrate) for c in got] == [("dj_one", "flac", 245, 0), ("dj_two", "mp3", 245, 320)]
    assert got[0].link == "slsk://dj_one/@@music/A - B.flac"


def test_soulseek_failures_are_explained(monkeypatch, tmp_path):
    from djtool import soulseek
    from djtool.models import Reference
    monkeypatch.setattr(soulseek, "other_client", lambda: "Nicotine+")
    monkeypatch.setattr(soulseek, "require", lambda *a: "sockseek")
    cfg = {"soulseek": {"username": "u", "password": "p", "preferred_formats": ["flac"], "length_tolerance": 3,
                        "search_timeout": 30, "max_candidates": 8, "sockseek_path": ""}}
    log_text = {"v": "[debug] [soulseek] Logged in as u\n0 results found"}

    def fake(cmd, **kw):
        if "title=love" in cmd:                          # the control search
            return type("P", (), {"stdout": f"{others[0]} results found", "stderr": "", "returncode": 0})
        Path(cmd[cmd.index("--log-file") + 1]).write_text(log_text["v"])
        return type("P", (), {"stdout": "[]\n", "stderr": "", "returncode": 1})

    others = [500]
    monkeypatch.setattr(soulseek, "run", fake)

    def why():
        with pytest.raises(soulseek.NothingFound) as e:
            soulseek.search(Reference(query="x", title="x"), cfg)
        return str(e.value)
    assert "Nicotine+" in why()
    monkeypatch.setattr(soulseek, "other_client", lambda: "")
    assert "Nobody" in why()
    others[0] = 0                                        # nothing for anyone: the network drops it
    assert "network blocks" in why().replace("\n", " ")
    log_text["v"] = "Login failed: INVALIDPASS"
    assert "login" in why()
    log_text["v"] = "timeout"
    assert "connect" in why()


def test_leading_track_number_is_not_the_artist():
    from djtool.resolve import split_artist_title
    assert split_artist_title("01 - yuta imai - breakthru (extended mix)") == ("yuta imai", "breakthru (extended mix)")
    assert split_artist_title("99 - Luftballons") == ("99", "Luftballons")
    assert split_artist_title("808 State - Pacific") == ("808 State", "Pacific")
