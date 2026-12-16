"""The user's own cues and comments survive, and everything can be put back."""
import shutil
import subprocess
import sys
from pathlib import Path

import mutagen
import pytest
from mutagen.id3 import COMM, GEOB, TCON, ID3

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from djtool import config, originals  # noqa: E402
from djtool.cli import export_file  # noqa: E402
from djtool.exporters import serato as S  # noqa: E402
from djtool.models import Analysis, GridMarker, Section  # noqa: E402

pytestmark = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")


def cue_data(name):
    return S.markers2_geob(S.markers2_payload([(0, 12.5, (204, 0, 0), name)], bpm_lock=False))


def make(tmp_path, ext, own=True):
    p = tmp_path / f"song.{ext}"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "sine=d=3", str(p)], check=True)
    f = mutagen.File(str(p))
    if f.tags is None:
        f.add_tags()
    if ext in ("mp3", "wav", "aiff"):
        f.tags.add(COMM(encoding=3, lang="eng", desc="", text="my notes"))
        f.tags.add(COMM(encoding=3, lang="eng", desc="iTunNORM", text="0000"))
        f.tags.add(TCON(encoding=3, text="My Genre"))
        if own:
            f.tags.add(GEOB(encoding=0, mime=S.MIME, filename="", desc="Serato Markers2", data=cue_data("MINE")))
    elif ext == "flac":
        f["COMMENT"], f["GENRE"] = "my notes", "My Genre"
        if own:
            f["SERATO_MARKERS_V2"] = S.vorbis_value("Serato Markers2", cue_data("MINE"))
    else:
        f["\xa9cmt"], f["\xa9gen"] = ["my notes"], ["My Genre"]
        if own:
            f["----:com.serato.dj:markersv2"] = [S.MP4FreeForm(S.vorbis_value("Serato Markers2", cue_data("MINE")).encode())]
    f.save()
    cfg = config.load("/nonexistent.yaml")
    cfg["library_dir"], cfg["tags"]["cover_art"] = str(tmp_path / "lib"), False
    a = Analysis(path=str(p), duration=3, bpm=128, key="Am", energy_level="High", genres=["House", "Techno"],
                 grid=[GridMarker(0.1, 128, 0)], sections=[Section(0.1, 1.5, "Intro"), Section(1.5, 3, "Drop 1", is_drop=True)])
    return p, a, cfg


def dump(p):
    f = mutagen.File(str(p))
    return {k: (repr(v) if isinstance(f.tags, ID3) else [bytes(x) if isinstance(x, bytes) else x for x in v]) for k, v in f.tags.items()} \
        if hasattr(f.tags, "items") else sorted(f.tags)


def cues(p):
    return [d for n, d in S.read_markers2(S.existing(mutagen.File(str(p)))) if n == "CUE"]


@pytest.mark.parametrize("ext", ["mp3", "wav", "aiff", "flac", "m4a"])
def test_own_cues_and_comment_survive(tmp_path, ext):
    from djtool.exporters.tags import _comment
    p, a, cfg = make(tmp_path, ext)
    before = dump(p)
    for _ in range(3):                                   # analyzing again doesn't pile anything up
        export_file(a, cfg, ["tags", "serato"])
        assert len(cues(p)) == 1 and b"MINE" in cues(p)[0]
        text = _comment(p)[0]
        assert text.startswith("High") and text.endswith("|| my notes") and text.count("my notes") == 1
    assert originals.restore(p, cfg) and dump(p) == before
    assert not originals.restore(p, cfg)


def test_own_cues_made_later_survive_but_the_tools_are_updated(tmp_path):
    p, a, cfg = make(tmp_path, "mp3", own=False)
    export_file(a, cfg, ["tags", "serato"])
    assert len(cues(p)) == 2
    a.sections.pop()
    export_file(a, cfg, ["tags", "serato"])
    assert len(cues(p)) == 1                             # its own cues are replaced
    f = mutagen.File(str(p))
    f.tags.setall("GEOB:Serato Markers2", [GEOB(encoding=0, mime=S.MIME, filename="", desc="Serato Markers2", data=cue_data("LATER"))])
    f.save()
    export_file(a, cfg, ["tags", "serato"])
    assert b"LATER" in cues(p)[0]
    assert f.tags["COMM:iTunNORM:eng"].text == ["0000"]


def test_no_backup_no_change(tmp_path, monkeypatch):
    p, a, cfg = make(tmp_path, "mp3")
    data = p.read_bytes()
    monkeypatch.setattr(originals, "write_json", lambda *a, **k: (_ for _ in ()).throw(OSError("disk full")))
    export_file(a, cfg, ["tags", "serato"])
    assert p.read_bytes() == data


@pytest.mark.parametrize("ext", ["mp3", "flac", "m4a"])
def test_cues_from_an_older_version_are_replaced(tmp_path, ext):
    p, a, cfg = make(tmp_path, ext, own=False)
    export_file(a, cfg, ["tags", "serato"])
    originals.store(cfg, p).unlink()                     # older versions kept no memory
    a.sections = [Section(0.5, 3, "Outro")]
    export_file(a, cfg, ["tags", "serato"])
    assert len(cues(p)) == 1 and b"Outro" in cues(p)[0]


def test_moved_cue_in_an_older_file_is_the_users(tmp_path):
    p, a, cfg = make(tmp_path, "mp3", own=False)
    export_file(a, cfg, ["tags", "serato"])
    originals.store(cfg, p).unlink()
    f = mutagen.File(str(p))
    f.tags.setall("GEOB:Serato Markers2", [GEOB(encoding=0, mime=S.MIME, filename="", desc="Serato Markers2", data=cue_data("MINE"))])
    f.save()
    export_file(a, cfg, ["tags", "serato"])
    assert b"MINE" in cues(p)[0]
