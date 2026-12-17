"""Command line: djtool get | analyze | show | check | export | models | doctor | ui"""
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
from .util import iter_audio, log, progress, to_local_path, to_windows_path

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


def export_file(a, cfg, targets) -> None:
    """What goes into the music file itself: tags, cover art, Serato data."""
    from . import artwork, originals
    from .exporters import serato, tags
    if not a.grid or not {"tags", "serato"} & set(targets):
        return
    try:
        originals.keep(Path(a.path), cfg)
    except Exception as e:  # noqa: BLE001
        log.warning("%s was not changed, because its original tags couldn't be saved first: %s", Path(a.path).name, e)
        return
    steps = [("tags", "tags", tags.write), ("tags", "cover art", artwork.embed), ("serato", "serato", serato.write)]
    for target, what, write in steps:
        if target in targets:
            try:
                write(a, cfg)
            except Exception as e:  # noqa: BLE001
                log.warning("%s: %s: %s", what, Path(a.path).name, e)


def export_libraries(analyses, cfg, targets) -> None:
    """The library files of the DJ programs. Rekordbox and Traktor files always contain every analyzed track."""
    from .exporters import engine, rekordbox, traktor
    if "rekordbox" in targets or "traktor" in targets:
        everything = all_stored(cfg)
        if "rekordbox" in targets:
            rekordbox.write_all(everything, cfg)
        if "traktor" in targets:
            traktor.write_all(everything, cfg)
    if "engine" in targets and analyses:
        engine.write_all([a for a in analyses if a.grid], cfg)


def export(analyses, cfg, targets) -> None:
    analyses = [a for a in analyses if a.grid]
    if not analyses:
        log.info("Nothing to export.")
        return
    progress("export")
    for a in analyses:
        export_file(a, cfg, targets)
    export_libraries(analyses, cfg, targets)


def cmd_get(args, cfg):
    from . import links
    from .pipeline import fetch
    queries = list(args.query)
    if args.file:
        queries += [ln.strip() for ln in Path(to_local_path(args.file)).read_text(encoding="utf-8").splitlines()
                    if ln.strip() and not ln.startswith("#")]
    done, songs = [], []
    for q in queries:
        q = links.unfold(q, cfg)
        songs += [s["url"] for s in links.expand(q, cfg)["songs"]] if q.startswith("http") and links.is_list(q) else [q]
    queries = songs
    for q in queries:
        try:
            got = fetch(q, cfg)
            done.append(got.path)
            for w in got.warnings:
                log.warning("%s: %s %s", got.path.name, w, q)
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
    from .doctor import checkup
    log.info("DJ Track Tool %s", __version__)
    for group in checkup(cfg):
        log.info("%s:", group["title"])
        for r in group["rows"]:
            log.info("  %-28s %s %s", r["name"], "OK " if r["ok"] else "-- ", r["note"])
    log.info("Exports go to: %s", to_windows_path(cfg.path("rekordbox_xml", "export").parent))


def cmd_ui(args, cfg):
    from .ui.server import serve
    serve(args.config, port=args.port, open_window=not args.no_open, keep_running=args.keep_running)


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

    u = sub.add_parser("ui", help="open the app window")
    u.add_argument("--port", type=int, default=8765)
    u.add_argument("--no-open", action="store_true", help="only start the server, don't open a window")
    u.add_argument("--keep-running", action="store_true", help="don't stop when the window is closed")
    u.set_defaults(func=cmd_ui)

    args = ap.parse_args(argv)
    cfg = C.load(args.config)
    _setup_logging(cfg, args.verbose)
    if args.cmd == "get" and not args.query and not args.file:
        ap.error("give a link, 'Artist - Title', or --file")
    args.func(args, cfg)


if __name__ == "__main__":
    main()
