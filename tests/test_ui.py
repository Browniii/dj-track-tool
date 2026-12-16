"""The app's server: access rules, seeking, jobs and settings (no network, no ML)."""
import json
import os
import shutil
import sys
import threading
import time
import wave
from pathlib import Path

import numpy as np
import pytest
import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from djtool import config as C, util, waveform  # noqa: E402
from djtool.models import Analysis, GridMarker, Section  # noqa: E402
from djtool.ui import library, settings  # noqa: E402
from djtool.ui.jobs import Runner  # noqa: E402
from djtool.ui.server import App, make_server  # noqa: E402


def wait(cond, seconds=10):
    end = time.time() + seconds
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.02)
    return False


@pytest.fixture
def conf(tmp_path):
    f = tmp_path / "config.yaml"
    shutil.copyfile(C.PROJECT_DIR / "config.example.yaml", f)
    with f.open("a", encoding="utf-8") as fh:
        fh.write(f"\nlibrary_dir: '{(tmp_path / 'lib').as_posix()}'\n")
    return f


@pytest.fixture
def site(tmp_path, conf):
    song = tmp_path / "A - B.wav"
    with wave.open(str(song), "wb") as w:
        w.setnchannels(1), w.setsampwidth(2), w.setframerate(22050)
        w.writeframes((np.sin(np.arange(22050 * 4) * 0.02) * 20000).astype(np.int16).tobytes())
    app = App(conf, 0)
    server = make_server(app)
    port = server.server_address[1]
    app.hosts = {f"127.0.0.1:{port}"}
    a = Analysis(path=str(song), duration=4, artist="A", title="B", bpm=120, key="Am",
                 grid=[GridMarker(0, 120, 0)], sections=[Section(0, 4, "Drop 1", "Am", 1, 1, True)])
    util.write_json(app.cfg.library / "analysis" / f"{util.file_id(song)}.json", a.to_dict())
    threading.Thread(target=server.serve_forever, daemon=True).start()
    s = requests.Session()
    s.headers["X-Token"] = app.token
    s.base, s.tid, s.song, s.app = f"http://127.0.0.1:{port}", util.file_id(song), song, app
    yield s
    server.shutdown()
    server.server_close()


def test_needs_token_and_right_host(site):
    url = site.base + "/api/state"
    assert requests.get(url).status_code == 403
    assert requests.get(url, headers={"X-Token": "nope"}).status_code == 403
    assert site.get(url, headers={"Host": "evil.example"}).status_code == 403
    assert requests.post(site.base + "/api/jobs", json={"kind": "export"}).status_code == 403
    assert site.get(url).json()["tracks"][0]["key"]["camelot"] == "8A"


def test_only_library_files_and_static_files_are_served(site):
    for path in ("/../server.py", "/..%2fserver.py", "/%2e%2e/server.py", "/api/track/../../config.yaml",
                 "/api/track/" + "0" * 16 + "/audio"):
        req = requests.Request("GET", site.base).prepare()
        req.url, req.headers["X-Token"] = site.base + path, site.app.token
        assert site.send(req).status_code == 404, path
    page = requests.get(site.base + "/")
    assert site.app.token in page.text and "frame-ancestors 'none'" in page.headers["Content-Security-Policy"]


def test_audio_ranges(site):
    url, data = f"{site.base}/api/track/{site.tid}/audio", site.song.read_bytes()
    assert site.get(url).content == data
    r = site.get(url, headers={"Range": "bytes=100-199"})
    assert r.status_code == 206 and r.content == data[100:200]
    assert r.headers["Content-Range"] == f"bytes 100-199/{len(data)}"
    assert site.get(url, headers={"Range": "bytes=-50"}).content == data[-50:]
    assert site.get(url, headers={"Range": f"bytes={len(data)}-"}).status_code == 416


def test_waveform_bands():
    t = np.arange(waveform.SR * 2) / waveform.SR
    low = waveform.bands(np.sin(2 * np.pi * 60 * t))
    high = waveform.bands(np.sin(2 * np.pi * 6000 * t))
    assert len(low) == 2 * waveform.RATE
    assert low[100:200, 0].min() > 240 and low[100:200, 2].max() < 5
    assert high[100:200, 2].min() > 200 and high[100:200, 0].max() < 5


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")
def test_waveform_endpoint(site):
    assert len(site.get(f"{site.base}/api/track/{site.tid}/waveform").content) == 4 * waveform.RATE * 3


def test_settings_keep_comments_and_hide_secrets(site, conf):
    url = site.base + "/api/settings"
    r = site.post(url, json={"soulseek.password": "p: #1'", "export.targets": ["tags", "engine"], "tags.cover_art": False})
    assert r.status_code == 200 and "p: #1'" not in r.text
    assert r.json()["filled"]["soulseek.password"] and r.json()["values"]["soulseek.password"] == ""
    cfg = C.load(conf)
    assert cfg["soulseek"]["password"] == "p: #1'" and cfg["export"]["targets"] == ["tags", "engine"]
    assert cfg["tags"]["cover_art"] is False and "# fake-FLAC threshold" in conf.read_text(encoding="utf-8")
    before = conf.read_text(encoding="utf-8")
    for bad in ({"tools.ffmpeg": "evil.exe"}, {"tags.key_notation": "x"}, {"export.targets": ["x"]}, {"tags.cover_art": "yes"}):
        assert site.post(url, json=bad).status_code == 400
    assert conf.read_text(encoding="utf-8") == before


def test_every_setting_exists(conf):
    assert set(settings.read(conf)["values"]) == set(settings.FIELDS)


def test_jobs_run_in_order_and_can_be_stopped(conf, monkeypatch):
    runner = Runner(conf)
    started = threading.Event()

    def slow(self, job, cfg):
        started.set()
        util.progress("export")
        util.run([sys.executable, "-c", "import time; time.sleep(60)"])

    monkeypatch.setattr(Runner, "_do_export", slow)
    first, second = runner.add("export", "one", {}), runner.add("export", "two", {})
    assert started.wait(5) and wait(lambda: first.stage == "export")
    assert runner.cancel(second.id) and second.state == "cancelled"
    t = time.time()
    runner.cancel(first.id)
    assert wait(lambda: first.finished) and first.state == "cancelled" and time.time() - t < 5
    monkeypatch.setattr(Runner, "_do_export", lambda self, job, cfg: 1 / 0)
    third = runner.add("export", "three", {})
    assert wait(lambda: third.finished) and third.state == "failed" and "zero" in third.error
    assert json.dumps(third.to_dict())


def test_run_still_times_out():
    import subprocess
    with pytest.raises(subprocess.TimeoutExpired):
        util.run([sys.executable, "-c", "import time; time.sleep(30)"], timeout=1)


def test_bad_requests(site):
    url = site.base + "/api/jobs"
    assert site.post(url, json={"kind": "get", "query": " "}).status_code == 400
    assert site.post(url, json={"kind": "rm"}).status_code == 400
    assert site.post(url, data="[1]").status_code == 400
    assert site.post(url, json={"kind": "check", "tracks": ["x" * 16]}).status_code == 404
    assert os.path.exists(site.song)


def test_library_index_follows_the_files(site):
    rows = lambda: {t["title"] for t in site.get(site.base + "/api/tracks").json()}
    cfg = site.app.cfg
    assert rows() == {"B"}
    folder = cfg.library / "analysis"
    for i in range(30):                                                  # enough to write the index file
        a = Analysis(path=str(site.song), duration=4, title=f"T{i}", bpm=120, grid=[GridMarker(0, 120, 0)])
        util.write_json(folder / f"{i:016x}.json", a.to_dict())
    assert len(rows()) == 31 and (cfg.library / "index.json").exists()
    (folder / f"{3:016x}.json").unlink()
    assert "T3" not in rows() and len(library.analyzed(cfg)) == 30
    a.path = str(site.song) + ".gone"
    util.write_json(folder / f"{5:016x}.json", a.to_dict())
    rows()
    assert library.check_files(cfg) and len(rows()) == 29 and not library.check_files(cfg)


def test_long_jobs_skip_finished_tracks_and_survive_a_restart(conf, tmp_path, monkeypatch):
    from djtool import analysis
    songs = [tmp_path / "music" / f"{i}.mp3" for i in range(5)]
    songs[0].parent.mkdir()
    for s in songs:
        s.write_bytes(b"x")
    done, hold = [], threading.Event()

    def fake(path, cfg, force=False, **kw):
        if threading.current_thread() is first.thread and len(done) >= 2:
            hold.wait(30)                                                # the app was "closed" here
            raise RuntimeError
        done.append(path.name)
        a = Analysis(path=str(path), duration=1, title=path.stem, bpm=120, grid=[GridMarker(0, 120, 0)])
        util.write_json(analysis.store_path(cfg, path), a.to_dict())
        return a

    monkeypatch.setattr(analysis, "analyze", fake)
    monkeypatch.setattr("djtool.cli.export_file", lambda *a: None)
    monkeypatch.setattr("djtool.cli.export_libraries", lambda *a: None)
    first = Runner(conf)
    first.add("analyze", "music", {"paths": [str(songs[0].parent)], "force": False})
    assert wait(lambda: len(done) == 2 and first.jobs[1].index == 3)
    second = Runner(conf)                                                # as if the app was closed and opened again
    job = second.jobs[1]
    assert wait(lambda: job.finished) and job.state == "done"
    assert job.total == 3 and "2 of 5" in job.note and len(done) == 5
    assert wait(lambda: util.read_json(C.load(conf).library / "queue.json") == [])
    hold.set()
    assert wait(lambda: first.jobs[1].finished)
