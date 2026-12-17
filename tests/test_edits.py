"""Editing, removing and deleting songs from the app."""
import subprocess
import sys
from pathlib import Path

import mutagen
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from djtool import config, edits, originals  # noqa: E402
from djtool.exporters import tags  # noqa: E402
from djtool.models import Analysis, GridMarker, KeyRegion  # noqa: E402
from djtool.ui import desktop, library, server  # noqa: E402
from djtool.util import file_id, write_json  # noqa: E402


def _song(tmp_path, cfg, name="a.mp3", **kw):
    p = tmp_path / name
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=d=1", "-metadata", "title=Old", "-metadata", "artist=Someone",
                    "-metadata", "album=Keep", str(p)], check=True)
    if p.suffix in (".wav", ".aiff"):                            # ffmpeg writes no ID3 tags into these
        tags.set_fields(p, {"title": "Old", "artist": "Someone", "album": "Keep"})
    a = Analysis(path=str(p), duration=1, bpm=128, grid=[GridMarker(0, 128, 0)], title="Old", artist="Someone", genres=["House"],
                 meta={"title": "Old", "artist": "Someone", "album": "Keep", "date": "2020-01-02", "year": "2020"}, **kw)
    (cfg.library / "analysis").mkdir(parents=True, exist_ok=True)
    write_json(cfg.library / "analysis" / f"{file_id(p)}.json", a.to_dict())
    return p, a


@pytest.fixture
def cfg(tmp_path):
    c = config.load("/nonexistent.yaml")
    c["library_dir"] = str(tmp_path / "lib")
    return c


@pytest.mark.parametrize("name", ["a.mp3", "a.flac", "a.m4a", "a.wav", "a.aiff", "a.ogg"])
def test_edit_changes_only_those_tags(tmp_path, cfg, name):
    p, a = _song(tmp_path, cfg, name)
    values = edits.clean({"title": " New  (VIP Mix)", "genres": "Techno, techno; Hard Dance", "year": "2021", "label": "L"})
    edits.apply(a, values, cfg)
    assert (a.title, a.genres, a.meta["year"], a.meta["mix"], a.artist) == ("New (VIP Mix)", ["Techno", "Hard Dance"], "2021", "VIP Mix", "Someone")
    raw = str(mutagen.File(str(p)).tags)
    assert all(x in raw for x in ("New (VIP Mix)", "Techno", "Hard Dance", "2021")) and "Old" not in raw
    edits.apply(a, {"label": "", "artist": "", "genres": []}, cfg)
    raw = str(mutagen.File(str(p)).tags)
    assert "Someone" not in raw and "Techno" not in raw and "New (VIP Mix)" in raw
    assert edits.undo(a) and a.title == "Old" and a.genres == ["House"] and a.meta["date"] == "2020-01-02"
    assert originals.restore(p, cfg) and "Old" in str(mutagen.File(str(p)).tags)


def test_edits_survive_a_new_analysis():
    a = Analysis(path="x", duration=1, title="Old", genres=["House"], meta={"title": "Old"})
    edits.change(a, {"title": "Mine", "genres": ["Techno"]})
    new = Analysis(path="x", duration=1, title="Old", genres=["Pop"], meta={"title": "Old"})
    edits.again(new, a.edits)
    assert (new.title, new.meta["title"], new.genres) == ("Mine", "Mine", ["Techno"])
    assert edits.undo(new) and (new.title, new.genres) == ("Old", ["Pop"])


@pytest.mark.parametrize("bad", [{"title": " "}, {"year": "21"}, {"path": "x"}, {"artist": 5}, {"album": "x" * 501}])
def test_bad_edits_are_refused(bad):
    with pytest.raises(ValueError):
        edits.clean(bad)


class _Runner:
    def __init__(self):
        import threading
        self.files, self.events, self.written, self.busy_with = threading.RLock(), [], [], None
    def publish(self, e): self.events.append(e)
    def update_libraries(self, paths): self.written += paths
    def working_on(self, path): return path == self.busy_with


def test_remove_undo_and_delete(tmp_path, cfg, monkeypatch):
    app = server.App.__new__(server.App)
    monkeypatch.setattr(server.App, "cfg", property(lambda self: cfg))
    app.runner = _Runner()
    (p, _), (q, _) = _song(tmp_path, cfg, "a.mp3"), _song(tmp_path, cfg, "b.mp3")
    one, two = file_id(p), file_id(q)
    added = {t["id"]: t["added"] for t in library.tracks(cfg)}
    assert app.change_tracks("edit", {"tracks": [one, two], "values": {"title": "Same", "artist": "New"}}) == {"done": 2}
    rows = library.tracks(cfg)
    assert {(t["title"], t["artist"]) for t in rows} == {("Old", "New")} and {t["id"]: t["added"] for t in rows} == added
    assert app.change_tracks("remove", {"tracks": [one, "../../x"]}) == {"done": 1}
    assert p.exists() and [t["id"] for t in library.tracks(cfg)] == [two]
    assert app.change_tracks("undo", {"tracks": [one]}) == {"done": 1} and len(library.tracks(cfg)) == 2
    app.runner.busy_with = str(p)
    with pytest.raises(server.HttpError):
        app.change_tracks("delete", {"tracks": [one]})
    app.runner.busy_with = None
    monkeypatch.setattr(desktop, "recycle", lambda paths: [Path(x).unlink() for x in paths if str(x).endswith("a.mp3")])
    with pytest.raises(server.HttpError, match="1 of 2"):       # the one Windows kept stays in the list
        app.change_tracks("delete", {"tracks": [one, two]})
    assert [t["id"] for t in library.tracks(cfg)] == [two] and q.exists()
    assert originals.store(cfg, p).exists()                     # brought back from the bin, its own tags are still known


def test_never_deletes_where_there_is_no_bin(monkeypatch):
    ran = []
    monkeypatch.setattr(desktop, "to_windows_path", lambda p: r"\\server\music\a.mp3")
    monkeypatch.setattr(desktop, "_run", lambda s, timeout=60: ran.append(s) or "")
    with pytest.raises(ValueError, match="Recycle Bin"):
        desktop.recycle(["x"])
    assert not any("Bin]::Send" in s for s in ran)


def test_bpm_and_key_can_be_typed(tmp_path, cfg):
    cfg["export"]["targets"] = ["tags", "serato"]
    p, a = _song(tmp_path, cfg, "a.mp3", key="Am", key_regions=[KeyRegion(0, 1, "Am", 0.9)])
    with pytest.raises(ValueError):
        edits.clean({"bpm": "fast"})
    with pytest.raises(ValueError):
        edits.clean({"key": "H"})
    edits.apply(a, edits.clean({"bpm": "174,5", "key": "9A"}), cfg)
    assert (a.bpm, a.grid[0].bpm, a.key, a.key_regions[0].key) == (174.5, 174.5, "Em", "Em") and len(a.beats) >= 3
    raw = mutagen.File(str(p)).tags
    assert str(raw["TBPM"]).startswith("174") or str(raw["TBPM"]).startswith("175")
    new = Analysis(path=str(p), duration=1, bpm=87, grid=[GridMarker(0, 87, 0)], key="C")          # analyzed again
    edits.again(new, a.edits)
    assert (new.bpm, new.key) == (174.5, "Em")
    assert edits.undo(new) and (new.bpm, new.key) == (87, "C")
