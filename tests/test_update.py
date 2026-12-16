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
