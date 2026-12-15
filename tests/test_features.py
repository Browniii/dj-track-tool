"""Energy, drops, loudness, metadata cleanup and section display."""
import shutil
import subprocess
import sys
import wave
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from djtool import config, energy, loudness, metadata  # noqa: E402
from djtool.models import Analysis, GridMarker, KeyRegion, Section  # noqa: E402

SR = 44100


def synth_track(seed=0):
    """Intro (hats) 0-30s, build 30-45 (louder noise, no bass), drop 45-75 (kick + noise),
    break 75-90 (quiet pad), drop 90-120. 120 BPM: a bar every 2 s, downbeats at 1, 3, 5..."""
    rng = np.random.default_rng(seed)
    t = np.arange(int(120 * SR)) / SR
    x = np.zeros_like(t, dtype=np.float32)
    hats = rng.normal(0, 1, len(t)).astype(np.float32)
    hats = np.diff(hats, prepend=0)                              # crude high-pass
    beat_phase = ((t - 1.0) % 0.5)
    kick = np.sin(2 * np.pi * 55 * t) * np.exp(-beat_phase * 12) * (t >= 1.0)

    def seg(a, b):
        return (t >= a) & (t < b)
    x += 0.03 * hats * seg(0, 30)
    x += 0.12 * hats * seg(30, 45)
    x += (0.8 * kick + 0.10 * hats) * (seg(45, 75) | seg(90, 120))
    x += 0.05 * np.sin(2 * np.pi * 330 * t) * seg(75, 90)
    return x.astype(np.float32)


def sections_rough():
    # boundaries a little off, like a structure model might give them
    return [Section(0, 30, "Intro"), Section(30, 44, "Part"), Section(44, 76, "Part"),
            Section(76, 89, "Part"), Section(89, 120, "Part")]


def _features():
    rms, bass, fps = energy.frame_features(synth_track(), SR)
    return rms, bass, fps, list(np.arange(1.0, 120, 2.0))


def test_drop_times():
    rms, bass, fps, db = _features()
    times = energy.find_drop_times(db, rms, bass, fps)
    assert len(times) == 2
    assert abs(times[0] - 45) < 0.01 and abs(times[1] - 90) <= 1.01


def test_drops_snap_boundaries():
    rms, bass, fps, db = _features()
    secs = sections_rough()
    drops = energy.apply_drops(secs, energy.find_drop_times(db, rms, bass, fps), bar=2.0)
    assert drops == [2, 4]
    assert abs(secs[2].start - 45.0) < 0.01 and secs[1].end == secs[2].start
    energy.section_energy(secs, rms, bass, fps)
    energy.label_sections(secs, drops, from_phrases=True)
    assert [s.label for s in secs] == ["Intro", "Build 1", "Drop 1", "Build 2", "Drop 2"]
    assert secs[2].energy > 0.9 and secs[0].energy < 0.3


def test_drops_split_phrases():
    """16-bar phrases that don't line up with the drop get split at the drop."""
    rms, bass, fps, db = _features()
    secs = [Section(1, 33, "P"), Section(33, 65, "P"), Section(65, 97, "P"), Section(97, 120, "P")]
    drops = energy.apply_drops(secs, energy.find_drop_times(db, rms, bass, fps), bar=2.0)
    starts = [round(s.start) for s in secs]
    assert 45 in starts and any(abs(s - 90) <= 1 for s in starts)
    assert all(secs[i].is_drop for i in drops) and len(drops) == 2


def test_phrase_labels_break_and_main():
    secs = [Section(0, 30, "P", energy=0.1), Section(30, 60, "P", energy=0.8), Section(60, 90, "P", energy=0.2),
            Section(90, 120, "P", energy=0.3), Section(120, 150, "P", energy=1.0), Section(150, 180, "P", energy=0.85),
            Section(180, 200, "P", energy=0.1)]
    energy.label_sections(secs, [4], from_phrases=True)
    assert [s.label for s in secs] == ["Intro", "Main 1", "Break 1", "Build 1", "Drop 1", "Main 2", "Outro"]


def test_energy_levels():
    cfg = config.load("/nonexistent.yaml")["energy"]
    hi = {"danceable": 0.95, "aggressive": 0.7, "party": 0.8, "relaxed": 0.1}
    lo = {"danceable": 0.2, "aggressive": 0.05, "party": 0.1, "relaxed": 0.9}
    assert energy.track_level(hi, 128, -7.5, cfg)[0] == "High"
    assert energy.track_level(lo, 85, -15, cfg)[0] == "Low"
    assert energy.track_level({}, 118, -11, cfg)[0] == "Medium"


def test_loudnorm_parse_and_replaygain():
    stderr = """[Parsed_loudnorm_0 @ 0x55] \n{\n\t"input_i" : "-8.20",\n\t"input_tp" : "-0.40",
\t"input_lra" : "4.10",\n\t"input_thresh" : "-18.31",\n\t"output_i" : "-24.01"\n}"""
    m = loudness.parse_loudnorm(stderr)
    assert m["lufs"] == -8.2 and m["true_peak_db"] == -0.4
    rg = loudness.replaygain(-8.2, -0.4)
    assert rg["rg_gain_db"] == -9.8 and abs(rg["rg_peak"] - 0.954993) < 1e-5


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")
def test_loudness_measure_real_ffmpeg(tmp_path):
    t = np.arange(SR * 10) / SR
    x = (0.1 * np.sin(2 * np.pi * 1000 * t) * 32767).astype(np.int16)     # 1 kHz at -20 dBFS
    p = tmp_path / "tone.wav"
    with wave.open(str(p), "wb") as w:
        w.setnchannels(1), w.setsampwidth(2), w.setframerate(SR)
        w.writeframes(x.tobytes())
    m = loudness.measure(p)
    assert -24 < m["lufs"] < -20                   # mono 1 kHz sine at -20 dBFS ~ -23 LUFS
    assert -21 < m["true_peak_db"] < -19


@pytest.mark.parametrize("raw,base,mix,remixer", [
    ("Glue (Extended Mix)", "Glue", "Extended Mix", ""),
    ("Glue (Bicep Remix) [Free Download]", "Glue", "Bicep Remix", "Bicep"),
    ("Opus - Four Tet Extended Remix", "Opus", "Four Tet Extended Remix", "Four Tet"),
    ("Strobe (Original Mix)", "Strobe", "Original Mix", ""),
    ("Losing It (Official Audio)", "Losing It", "", ""),
    ("Song ft. Someone (VIP Mix)", "Song feat. Someone", "VIP Mix", ""),
    ("Track (Club Edit)", "Track", "Club Edit", ""),
])
def test_split_mix(raw, base, mix, remixer):
    assert metadata.split_mix(raw) == (base, mix, remixer)


def test_tidy_and_filename():
    assert metadata.tidy("My_Track www.promo.com (HQ)") == "My Track"
    assert metadata.from_filename(Path("03 - Artist - Song (Extended Mix).flac")) == ("Artist", "Song (Extended Mix)")


def test_build_metadata_download_vs_own_file():
    db = {"musicbrainz": {"artist": "Bicep", "title": "Glue", "isrcs": ["GBCFB1700586"],
                          "release": {"title": "Bicep", "date": "2017-09-01", "label": "Ninja Tune", "catno": "ZEN248"}},
          "discogs": {"label": "Ninja Tune", "year": "2017", "catno": "ZEN248"}}
    own = {"artist": "bicep", "title": "glue (original mix)", "album": "My Mix CD"}
    m = metadata.build(own, "", "", db, Path("x.mp3"))
    assert m["artist"] == "bicep" and m["title"] == "glue (Original Mix)"       # your tags kept
    assert m["album"] == "My Mix CD" and m["label"] == "Ninja Tune" and m["year"] == "2017"
    m2 = metadata.build({"artist": "uploader", "title": "track01"}, "Bicep", "Glue",
                        db, Path("Bicep - Glue (Extended Mix).flac"), trust_db=True)
    assert m2["artist"] == "Bicep" and m2["title"] == "Glue (Extended Mix)" and m2["mix"] == "Extended Mix"
    assert m2["album"] == "Bicep" and m2["catalog"] == "ZEN248" and m2["isrc"] == "GBCFB1700586"
    assert metadata.file_name(m2, "{artist} - {title}") == "Bicep - Glue (Extended Mix)"


def _analysis():
    secs = [Section(0, 30, "Intro", "Am", energy=0.2), Section(30, 45, "Build 1", "Am", energy=0.5),
            Section(45, 75, "Drop 1", "Am", energy=1.0, is_drop=True), Section(75, 90, "Break 1", "Am", energy=0.3),
            Section(90, 120, "Drop 2", "Bm", energy=0.95, is_drop=True), Section(120, 130, "Main 1", "Bm", energy=0.7),
            Section(130, 140, "Main 2", "Bm", energy=0.7), Section(140, 150, "Main 3", "Bm", energy=0.7),
            Section(150, 180, "Outro", "Bm", energy=0.2)]
    return Analysis(path="/x.mp3", duration=180, bpm=128, grid=[GridMarker(1.0, 128, 0)], key="Am",
                    key_regions=[KeyRegion(0, 90, "Am"), KeyRegion(90, 180, "Bm")], sections=secs,
                    energy_level="High", loudness={"lufs": -7.9, "true_peak_db": -0.3, "rg_gain_db": -10.1,
                                                   "rg_peak": 0.966})


def test_hot_cues_keep_drops():
    from djtool.exporters import hot_cue_sections
    hc = hot_cue_sections(_analysis(), 8)
    labels = [s.label for s in hc]
    assert len(hc) == 8 and "Drop 1" in labels and "Drop 2" in labels and labels[0] == "Intro"
    assert [s.start for s in hc] == sorted(s.start for s in hc)


def test_comment_grouping_and_timeline():
    from djtool.analysis import timeline
    from djtool.exporters import comment_text, grouping_text
    cfg = config.load("/nonexistent.yaml")
    a = _analysis()
    c = comment_text(a, cfg)
    assert c.startswith("High | 8A→10A | 0:00 Intro 8A") and "0:45 DROP 1 8A" in c
    assert grouping_text(a, cfg) == "High Energy"
    lines = timeline(a)
    assert "Energy High" in lines[1] and "-7.9 LUFS" in lines[1]
    assert any("Drop 1" in ln and "<-- DROP" in ln for ln in lines)
