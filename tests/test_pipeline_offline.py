"""End-to-end analyze() run with the ML tools stubbed out (needs ffmpeg only)."""
import shutil
import sys
import wave
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from djtool import analysis, config  # noqa: E402
from test_features import SR, synth_track  # noqa: E402

pytestmark = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")


def test_analyze_offline(tmp_path, monkeypatch):
    x = synth_track()
    p = tmp_path / "03 - Some Artist - Big Tune (Extended Mix).wav"
    with wave.open(str(p), "wb") as w:
        w.setnchannels(1), w.setsampwidth(2), w.setframerate(SR)
        w.writeframes((x * 32767 * 0.9).astype(np.int16).tobytes())

    beats = np.arange(1.0, 120, 0.5)
    monkeypatch.setattr(analysis.B, "has_beat_this", lambda: True)
    monkeypatch.setattr(analysis.B, "beats_beat_this", lambda wav, cfg: {"beats": beats.tolist(), "downbeats": beats[::4].tolist()})
    monkeypatch.setattr(analysis.B.sections, "find", lambda *a, **k: {})
    monkeypatch.setattr(analysis.B, "has_essentia", lambda: False)
    monkeypatch.setattr(analysis.dbtags, "collect", lambda *a, **k: {})

    cfg = config.load("/nonexistent.yaml")
    cfg["library_dir"] = str(tmp_path / "lib")
    cfg["analysis"]["phrase_bars"] = 8            # 16 s phrases on this 2-minute test track
    cfg["metadata"]["rename_files"] = True
    res = analysis.analyze(p, cfg, force=True)

    assert res.bpm == 120.0 and len(res.grid) == 1
    assert res.drops, "the kick coming in should be found as a drop"
    assert any(abs(d.start - 45) < 0.01 for d in res.drops)
    assert res.loudness["lufs"] < -5 and "rg_gain_db" in res.loudness
    assert res.energy_level in ("Low", "Medium", "High")
    assert res.meta["artist"] == "Some Artist" and res.meta["title"] == "Big Tune (Extended Mix)"
    assert Path(res.path).name == "Some Artist - Big Tune (Extended Mix).wav" and Path(res.path).exists()
    assert analysis.load_stored(cfg, Path(res.path)) is not None

    from djtool.exporters import traktor
    cfg["export"]["traktor_nml"] = str(tmp_path / "t.nml")
    traktor.write_all([res], cfg)
    nml = (tmp_path / "t.nml").read_text(encoding="utf-8")
    assert 'MIX="Extended Mix"' in nml and "Drop 1" in nml
