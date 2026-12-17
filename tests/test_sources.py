"""Tests for portable fallback lossless sources: discovery, archive unpacking, downloads and pipeline wiring."""
from __future__ import annotations

import json
import os
import stat
import zipfile
from pathlib import Path
from unittest import mock

import pytest

from djtool import config, pipeline, soulseek, sources
from djtool.models import Reference
from djtool.ui import connections, settings


def _make_source(root: Path, src_id: str, name: str, hosts: list[str], services: list[str],
                 script: str, *, kind: str = "downloader", pkg_fmt: int = 3,
                 options: list | None = None, env: dict | None = None, browser: bool = False) -> Path:
    d = root / src_id
    d.mkdir(parents=True, exist_ok=True)
    exe_name = f"{src_id}.sh"
    exe = d / exe_name
    exe.write_text("#!/usr/bin/env bash\n" + script + "\n", encoding="utf-8")
    exe.chmod(exe.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    manifest = {
        "id": src_id,
        "name": name,
        "version": "1.0.5",
        "package_format": pkg_fmt,
        "kind": kind,
        "services": services,
        "hosts": hosts,
        "executable": {"linux-x64": exe_name, "linux-arm64": exe_name},
        "args": ["{url}", "--output", "{output}"],
        "options": options or [],
        "env": env or {},
        "browser": browser,
    }
    (d / "extension.json").write_text(json.dumps(manifest), encoding="utf-8")
    return d


def _cfg(tmp_path: Path, src_root: Path) -> config.Config:
    cfg = config.load()
    cfg["library_dir"] = str(tmp_path / "lib")
    cfg["music_dir"] = str(tmp_path / "music")
    cfg["sources"]["dir"] = str(src_root)
    cfg["sources"]["enabled"] = True
    return cfg


def test_discovery_filters_and_orders(tmp_path: Path):
    root = tmp_path / "sources"
    _make_source(root, "zeus", "Zeus", ["tidal.com", "qobuz.com"], ["Tidal", "Qobuz"], "exit 0")
    _make_source(root, "apollo", "Apollo", ["tidal.com", "deezer.com"], ["Tidal", "Deezer"], "exit 0")
    _make_source(root, "oldpkg", "OldPkg", ["tidal.com"], ["Tidal"], "exit 0", pkg_fmt=2)
    _make_source(root, "odesli", "Odesli", ["open.spotify.com"], ["Spotify"], "exit 0", kind="resolver")
    _make_source(root, "off", "Disabled", ["tidal.com"], ["Tidal"], "exit 0")
    (root / "settings.json").write_text(json.dumps({"disabled": ["off"]}), encoding="utf-8")

    cfg = _cfg(tmp_path, root)
    srcs = sources.available(cfg)
    assert [e.id for e in srcs] == ["apollo", "zeus"]
    assert srcs[0].takes("https://listen.tidal.com/track/123")
    assert not srcs[0].takes("https://open.qobuz.com/track/123")

    cfg["sources"]["order"] = ["zeus"]
    assert [e.id for e in sources.available(cfg)] == ["zeus"]

    ok, msg = sources.status(cfg)
    assert ok and "Zeus" in msg


def test_dropped_archive_unpacks_automatically(tmp_path: Path):
    root = tmp_path / "sources"
    root.mkdir()
    pkg = root / "nereus.fext"
    manifest = {
        "id": "nereus", "name": "Nereus", "version": "1.0.8", "package_format": 3,
        "kind": "downloader", "services": ["Tidal"], "hosts": ["tidal.com"],
        "executable": {"linux-x64": "nereus", "linux-arm64": "nereus"},
        "args": ["{url}", "--output", "{output}"],
    }
    with zipfile.ZipFile(pkg, "w") as zf:
        zf.writestr("extension.json", json.dumps(manifest))
        zf.writestr("nereus", "#!/usr/bin/env bash\nexit 0\n")

    cfg = _cfg(tmp_path, root)
    srcs = sources.available(cfg)
    assert [s.id for s in srcs] == ["nereus"]
    assert not pkg.exists()
    assert (root / "nereus" / "nereus").is_file()


def test_placeholder_and_option_selection(tmp_path: Path):
    root = tmp_path / "sources"
    opts = [
        {
            "key": "quality", "label": "Quality", "default": "hires",
            "choices": [
                {"value": "cd", "label": "CD", "audio_quality": "cd"},
                {"value": "hires", "label": "Hi-Res", "audio_quality": "hires"},
            ],
            "args": ["--quality", "{value}"],
        },
        {
            "key": "region", "label": "Region", "default": "us",
            "choices": [{"value": "us", "label": "US"}, {"value": "eu", "label": "EU"}],
            "args": ["--region", "{value}"],
        },
    ]
    _make_source(root, "apollo", "Apollo", ["tidal.com"], ["Tidal"], "exit 0", options=opts)
    (root / "settings.json").write_text(json.dumps({"options": {"apollo/region": "eu"}}), encoding="utf-8")
    cfg = _cfg(tmp_path, root)
    src = sources.available(cfg)[0]
    assert sources._option_values(src, cfg, root, {}) == ["--quality", "cd", "--region", "eu"]
    filled = sources._fill("{url} -> {output}", {"url": "https://x/{output}", "output": "/tmp/out"})
    assert filled == "https://x/{output} -> /tmp/out"


@pytest.mark.skipif(os.name == "nt", reason="Runs bash mock binary under WSL/Linux")
def test_download_runs_source_and_parses_events(tmp_path: Path, monkeypatch):
    root = tmp_path / "sources"
    ev = sources._EVENT_PREFIX
    env_key = sources._ENV_EVENTS
    script = f"""
out=""
while [ $# -gt 0 ]; do
  if [ "$1" = "--output" ]; then out="$2"; shift 2; else shift; fi
done
echo '{ev}{{"event":"stage","text":"Fetching"}}'
echo '{ev}{{"event":"progress","value":0.5}}'
if [ "${env_key}" != "1" ] || [ -z "$APOLLO_HOME" ] || [ -z "$CLOAKBROWSER_HOME" ]; then
  echo '{ev}{{"event":"error","code":"env","message":"missing env"}}'
  exit 2
fi
mkdir -p "$out"
printf 'fLaCdummy' > "$out/Artist - Song.flac"
echo "{ev}{{\\"event\\":\\"saved\\",\\"path\\":\\"$out/Artist - Song.flac\\"}}"
"""
    _make_source(root, "apollo", "Apollo", ["tidal.com"], ["Tidal"], script,
                 env={"APOLLO_HOME": "{data}"}, browser=True)
    cfg = _cfg(tmp_path, root)
    monkeypatch.setattr(sources, "_native", lambda p: str(p))
    monkeypatch.setattr(sources, "_out_dir", lambda dest: Path(dest) / "sub")
    (tmp_path / "work" / "sub").mkdir(parents=True)

    src = sources.available(cfg)[0]
    stream = sources.Stream(src, "https://tidal.com/track/1", "Tidal", "Artist - Song")
    got = sources.download(stream, cfg, tmp_path / "work")
    assert got is not None and got.name == "Artist - Song.flac" and got.read_bytes() == b"fLaCdummy"


def test_pipeline_falls_back_to_sources_and_pauses_blocked_soulseek(tmp_path: Path, monkeypatch):
    root = tmp_path / "sources"
    _make_source(root, "apollo", "Apollo", ["tidal.com"], ["Tidal"], "exit 0")
    cfg = _cfg(tmp_path, root)
    cfg["soulseek"]["username"] = "u"
    cfg["soulseek"]["password"] = "p"
    soulseek._paused_until = 0.0

    fake_flac = tmp_path / "work" / "Artist - Song.flac"
    fake_flac.parent.mkdir(parents=True)
    fake_flac.write_bytes(b"fLaC")

    src = sources.available(cfg)[0]
    stream = sources.Stream(src, "https://tidal.com/track/1", "Tidal", "Artist - Song")

    monkeypatch.setattr(pipeline.lossless, "search", lambda ref, c: [])
    monkeypatch.setattr(soulseek, "search", mock.Mock(side_effect=soulseek.NothingFound(soulseek.BLOCKED)))
    monkeypatch.setattr(sources, "search", lambda ref, c: [stream])
    monkeypatch.setattr(sources, "download", lambda cand, c, work: fake_flac)
    monkeypatch.setattr(pipeline, "probe", lambda f, c: mock.Mock(lossless=True))
    monkeypatch.setattr(pipeline, "verify", lambda f, ref, c, ra, allow_extended=False: mock.Mock(
        ok=True, confirmed=True, acoustid=None, to_dict=lambda: {"ok": True}))

    ref = Reference(query="Artist - Song", artist="Artist", title="Song")
    hit, why = pipeline._lossless_copy(ref, cfg, tmp_path / "work")
    assert why == "" and hit is not None
    f, ident = hit
    assert f == fake_flac
    assert ident["downloaded_from"] == "Apollo (Tidal)"
    assert not soulseek.usable(cfg)
    soulseek._paused_until = 0.0


def test_settings_and_connection_test(tmp_path: Path):
    root = tmp_path / "sources"
    _make_source(root, "apollo", "Apollo", ["tidal.com"], ["Tidal"], "exit 0")
    cfg_path = tmp_path / "config.yaml"
    settings.write({"sources.enabled": True, "sources.dir": str(root), "sources.quality": "hires"}, path=cfg_path)
    data = settings.read(path=cfg_path)
    assert data["values"]["sources.enabled"] is True
    assert data["values"]["sources.dir"] == str(root)
    assert data["values"]["sources.quality"] == "hires"

    cfg = config.load(cfg_path)
    res = connections.test(cfg, "sources", {})
    assert res["ok"] is True and "Apollo" in res["text"]
