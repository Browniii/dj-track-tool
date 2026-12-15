"""Command line: djtool get | analyze | show | check | export | models | doctor"""
from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

import requests

from . import __version__
from . import backends as B
from . import config as C
from .analysis import all_stored, analyze, load_stored
from .util import iter_audio, log, to_local_path, to_windows_path, which

TARGETS = ("tags", "serato", "rekordbox", "traktor", "engine")


def _setup_logging(cfg, verbose: bool):
    logdir = cfg.library / "logs"
    logdir.mkdir(parents=True, exist_ok=True)
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(message)s")
    fh = logging.FileHandler(logdir / "djtool.log", encoding="utf-8")
    fh.setFormatter(fmt)
    sh = logging.StreamHandler(sys.stdout)
    sh.setFormatter(logging.Formatter("%(message)s"))
    log.handlers[:] = [fh, sh]
    log.setLevel(logging.DEBUG if verbose else logging.INFO)
    fh.setLevel(logging.DEBUG)


def export(analyses, cfg, targets) -> None:
    from . import artwork
    from .exporters import engine, rekordbox, serato, tags, traktor
    analyses = [a for a in analyses if a.grid]
    if not analyses:
        log.info("Nothing to export.")
        return
    for a in analyses:
        if "tags" in targets:
            try:
                tags.write(a, cfg)
            except Exception as e:  # noqa: BLE001
                log.warning("tags: %s: %s", Path(a.path).name, e)
            try:
                artwork.embed(a, cfg)
            except Exception as e:  # noqa: BLE001
                log.warning("cover art: %s: %s", Path(a.path).name, e)
        if "serato" in targets:
            try:
                serato.write(a, cfg)
            except Exception as e:  # noqa: BLE001
                log.warning("serato: %s: %s", Path(a.path).name, e)
    # library-wide files always contain every analyzed track
    everything = all_stored(cfg)
    if "rekordbox" in targets:
        rekordbox.write_all(everything, cfg)
    if "traktor" in targets:
        traktor.write_all(everything, cfg)
    if "engine" in targets:
        engine.write_all(analyses, cfg)


def cmd_get(args, cfg):
    from .pipeline import get
    queries = list(args.query)
    if args.file:
        queries += [ln.strip() for ln in Path(to_local_path(args.file)).read_text(encoding="utf-8").splitlines()
                    if ln.strip() and not ln.startswith("#")]
    done = []
    for q in queries:
        try:
            p = get(q, cfg)
            if p:
                done.append(p)
        except Exception as e:  # noqa: BLE001
            log.error("Failed: %s: %s", q, e)
    if done and not args.no_export:
        export([load_stored(cfg, p) for p in done if load_stored(cfg, p)], cfg, args.targets or cfg["export"]["targets"])
    log.info("Done: %d of %d", len(done), len(queries))


def cmd_analyze(args, cfg):
    results = []
    for f in iter_audio(args.paths):
        log.info("=== %s", f.name)
        try:
            results.append(analyze(f, cfg, force=args.force))
        except Exception as e:  # noqa: BLE001
            log.error("Failed: %s: %s", f.name, e)
    if results and not args.no_export:
        export(results, cfg, args.targets or cfg["export"]["targets"])


def cmd_check(args, cfg):
    from .resolve import download_reference_audio, resolve
    from .verify import verify
    import tempfile
    ref = resolve(args.link, cfg) if args.link else None
    with tempfile.TemporaryDirectory() as tmp:
        ref_audio = download_reference_audio(ref, Path(tmp), cfg) if ref else None
        for f in iter_audio(args.paths):
            log.info("=== %s", f.name)
            rep = verify(f, ref, cfg, ref_audio, allow_extended=True)
            log.info("Result: %s%s", "OK" if rep.ok else "PROBLEM",
                     "" if rep.confirmed else " (identity not confirmed)")


def cmd_export(args, cfg):
    if args.paths:
        items = [load_stored(cfg, f) for f in iter_audio(args.paths)]
        items = [a for a in items if a]
    else:
        items = all_stored(cfg)
    export(items, cfg, args.targets or cfg["export"]["targets"])


def cmd_show(args, cfg):
    from .analysis import timeline
    items = [load_stored(cfg, f) for f in iter_audio(args.paths)] if args.paths else all_stored(cfg)
    items = [a for a in items if a]
    if args.drops_only:
        items = [a for a in items if a.drops]
    if not items:
        log.info("No analyzed tracks found. Run: djtool analyze <files>")
    for a in items:
        for line in timeline(a, cfg["tags"]["key_notation"]):
            log.info(line)
        log.info("")


def cmd_models(args, cfg):
    d = B.models_dir(cfg)
    for name, urls in B.model_files(cfg).items():
        for url in urls:
            dst = d / url.rsplit("/", 1)[1]
            if dst.exists() and not args.force:
                continue
            log.info("Downloading %s", dst.name)
            r = requests.get(url, timeout=300)
            if not r.ok and "feature-extractors" in url:   # older path on the model server
                r = requests.get(url.replace("feature-extractors", "music-style-classification"), timeout=300)
            r.raise_for_status()
            dst.write_bytes(r.content)
    log.info("Models in %s", d)


def cmd_doctor(args, cfg):
    def row(name, ok, note=""):
        log.info("  %-28s %s %s", name, "OK " if ok else "-- ", note)
    log.info("DJ Track Tool %s", __version__)
    log.info("Programs:")
    for exe, key in (("ffmpeg", "ffmpeg"), ("ffprobe", "ffprobe"), ("fpcalc", "fpcalc"),
                     ("fakeflac-go", "fakeflac"), ("yt-dlp", "yt_dlp"), ("spotdl", "spotdl"),
                     ("allin1", "allin1")):
        p = which(exe, cfg["tools"].get(key))
        row(exe, bool(p), p or "")
    p = which("sockseek", cfg["soulseek"].get("sockseek_path") or None)
    row("sockseek", bool(p), p or "")
    log.info("Python libraries:")
    for mod in ("beat_this", "essentia", "mutagen", "pyrekordbox", "acoustid", "rapidfuzz"):
        try:
            __import__(mod)
            row(mod, True)
        except Exception as e:  # noqa: BLE001
            row(mod, False, type(e).__name__)
    have = (B.models_dir(cfg) / f"{B.EFFNET}.pb").exists()
    row("genre/mood models", have, "" if have else "run: djtool models")
    log.info("Settings:")
    s, d = cfg["soulseek"], cfg["databases"]
    row("soulseek login", bool(s["username"] and s["password"]))
    row("music_dir", bool(cfg["music_dir"]), cfg["music_dir"])
    for k in ("acoustid_key", "lastfm_key", "discogs_token"):
        row(k, bool(d.get(k)), "" if d.get(k) else "(optional)")
    row("engine_library", bool(cfg["export"].get("engine_library")), "(only for Engine DJ)")
    log.info("Exports go to: %s", to_windows_path(cfg.path("rekordbox_xml", "export").parent))


def main(argv=None):
    ap = argparse.ArgumentParser(prog="djtool", description=__doc__)
    ap.add_argument("-c", "--config")
    ap.add_argument("-v", "--verbose", action="store_true")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def targets(p):
        p.add_argument("-t", "--targets", nargs="+", choices=TARGETS,
                       help="what to write (default: export.targets in config)")

    g = sub.add_parser("get", help="find a song from a link or 'Artist - Title', download, verify, analyze, tag")
    g.add_argument("query", nargs="*")
    g.add_argument("-f", "--file", help="text file with one link/query per line")
    g.add_argument("--no-export", action="store_true")
    targets(g)
    g.set_defaults(func=cmd_get)

    a = sub.add_parser("analyze", help="analyze files/folders you already have")
    a.add_argument("paths", nargs="+")
    a.add_argument("--force", action="store_true", help="redo tracks analyzed before")
    a.add_argument("--no-export", action="store_true")
    targets(a)
    a.set_defaults(func=cmd_analyze)

    c = sub.add_parser("check", help="double-check files (quality, fingerprint vs a link)")
    c.add_argument("paths", nargs="+")
    c.add_argument("--link", help="link/query the file should match")
    c.set_defaults(func=cmd_check)

    e = sub.add_parser("export", help="write tags / DJ library files from saved analyses")
    e.add_argument("paths", nargs="*")
    targets(e)
    e.set_defaults(func=cmd_export)

    s = sub.add_parser("show", help="show sections, drops, keys and energy of analyzed tracks")
    s.add_argument("paths", nargs="*")
    s.add_argument("--drops-only", action="store_true", help="only tracks that have drops")
    s.set_defaults(func=cmd_show)

    m = sub.add_parser("models", help="download the Essentia genre/mood models")
    m.add_argument("--force", action="store_true")
    m.set_defaults(func=cmd_models)

    d = sub.add_parser("doctor", help="show which tools and settings are working")
    d.set_defaults(func=cmd_doctor)

    args = ap.parse_args(argv)
    cfg = C.load(args.config)
    _setup_logging(cfg, args.verbose)
    if args.cmd == "get" and not args.query and not args.file:
        ap.error("give a link, 'Artist - Title', or --file")
    args.func(args, cfg)


if __name__ == "__main__":
    main()
