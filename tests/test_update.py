"""BPM per section, songs from older versions, covers, and noticing that the app was updated."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from djtool import artwork, config  # noqa: E402
from djtool.models import Analysis, GridMarker, Section  # noqa: E402
from djtool.tempo import section_bpm  # noqa: E402
from djtool.ui import library, server  # noqa: E402
from djtool.util import file_id, write_json  # noqa: E402


def test_bpm_of_each_section():
    one = [GridMarker(0.1, 155, 0)]
    assert section_bpm(one, 0, 30) == section_bpm(one, 100, 130) == (155, 155)
    two = [GridMarker(0, 120, 1), GridMarker(60, 150, 1)]
    assert section_bpm(two, 0, 60) == (120, 120)
    assert section_bpm(two, 60, 90) == (150, 150)
    assert section_bpm(two, 59.6, 90) == (150, 150)      # only touches the old tempo
    assert section_bpm(two, 30, 90) == (120, 150)
    assert section_bpm([], 0, 10) == (0, 0)


def test_songs_from_an_older_version_are_offered(tmp_path):
    cfg = config.load("/nonexistent.yaml")
    cfg["library_dir"] = str(tmp_path / "lib")
    for name, version in (("old.mp3", 2), ("new.mp3", Analysis.version)):
        p = tmp_path / name
        p.write_bytes(b"x")
        a = Analysis(path=str(p), duration=60, bpm=128, grid=[GridMarker(0, 128, 1)], sections=[Section(0, 60, "Intro")])
        a.version = version
        (tmp_path / "lib" / "analysis").mkdir(parents=True, exist_ok=True)
        write_json(tmp_path / "lib" / "analysis" / f"{file_id(p)}.json", a.to_dict())
    assert library.outdated(cfg) == [str(tmp_path / "old.mp3")]
    assert {t["title"]: bool(t.get("old")) for t in library.tracks(cfg)} == {"old": True, "new": False}


def test_songs_from_an_older_version_are_updated_on_opening(tmp_path, monkeypatch):
    added = []
    app = server.App.__new__(server.App)
    app.config_path = "/nonexistent.yaml"
    app.runner = type("R", (), {"jobs": {}, "add": lambda self, kind, title, args: added.append((kind, args))})()
    old = [tmp_path / f"{i}.mp3" for i in range(server.AUTO_UPDATE + 1)]
    for p in old:
        p.write_bytes(b"x")
    paths = [str(p) for p in old]
    found = [*paths[:2], str(tmp_path / "gone.mp3")]
    monkeypatch.setattr(library, "outdated", lambda cfg: found)
    app.update_songs()
    assert added == [("analyze", {"paths": paths[:2]})]
    app.runner.jobs = {1: type("J", (), {"kind": "analyze", "finished": 0, "args": {"paths": paths[:2]}})()}     # already in the queue
    app.update_songs()
    app.runner.jobs, found[:] = {}, paths                                     # hours of work: only when asked
    app.update_songs()
    assert len(added) == 1


def test_server_notices_new_files(monkeypatch):
    app = server.App.__new__(server.App)
    app.runner = type("R", (), {"busy": False})()
    app.code = server._code()
    assert not app.outdated()
    monkeypatch.setattr(server, "_code", lambda: {"x.py": 1.0})
    assert app.outdated()
    app.runner.busy = True                               # never in the middle of a job
    assert not app.outdated()


def test_cover_is_also_found_without_the_mix_name(monkeypatch):
    asked = []

    def get(url, ua, **params):
        asked.append(params.get("term") or params.get("q"))
        found = [{"artistName": "A", "trackName": "Song", "artworkUrl100": "http://x/100x100bb.jpg"}] if params.get("term") == "A Song" else []
        return type("Resp", (), {"json": lambda self: {"results": found, "data": []}})()
    monkeypatch.setattr(artwork, "_get", get)
    assert artwork.candidates(Analysis(path="x", duration=1, artist="A", title="Song (Extended Mix)"), "ua")[0][0] == "itunes"
    asked.clear()                                        # a remix can have its own cover, so its name is kept
    assert artwork.candidates(Analysis(path="x", duration=1, artist="A", title="Song (B Remix)"), "ua") == []
    assert all("Remix" in q for q in asked)


def test_closing_stops_everything_and_keeps_unfinished_jobs(tmp_path, monkeypatch):
    import threading
    import time

    import pytest
    import requests
    import yaml

    from djtool.ui.jobs import Runner
    from djtool.util import progress, read_json
    conf = tmp_path / "config.yaml"
    conf.write_text(yaml.safe_dump({"library_dir": str(tmp_path / "lib"), "music_dir": str(tmp_path)}))
    began, steps = threading.Event(), []

    def work(self, job, cfg):
        began.set()
        for i in range(400):
            progress("beats")
            time.sleep(0.02)
            steps.append(i)                              # a step that has begun is finished
    monkeypatch.setattr(Runner, "_do_analyze", work)
    app = server.App(conf, 0)
    srv = server.make_server(app)
    port = srv.server_address[1]
    app.hosts.add(f"127.0.0.1:{port}")
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    app.runner.add("analyze", "one", {"paths": ["a"]})
    app.runner.add("analyze", "two", {"paths": ["b"]})
    assert began.wait(5)
    url = f"http://127.0.0.1:{port}/api/quit"
    assert requests.post(url, timeout=5).status_code == 403          # another website
    assert requests.post(url, headers={"X-App-Window": "1"}, timeout=5).json() == {"app": "stopped"}
    with pytest.raises(requests.ConnectionError):
        requests.get(url, timeout=2)
    app.runner.close(5)
    assert app.runner.current is None and 0 < len(steps) < 400
    assert [j["title"] for j in read_json(tmp_path / "lib" / "queue.json")] == ["one", "two"]
