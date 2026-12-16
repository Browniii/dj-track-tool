# DJ Track Tool — notes for Claude Code

Python tool for a DJ on Windows. Paste a link (YouTube/Spotify/SoundCloud/Bandcamp) or
"Artist - Title" → find the best copy on Soulseek → verify it → analyze → write metadata for
Serato, Rekordbox, Traktor and Engine DJ. See README.md for the user-facing description.

## Status (2026-12-15)
- Published: https://github.com/Browniii/dj-track-tool (public). D: is exFAT, so git needs
  `safe.directory` for this folder (set per command with GIT_CONFIG_* env vars, not globally).
- Setup runs end to end in WSL Ubuntu 26.04. Other projects use the same Ubuntu: never `wsl --shutdown`
  or `--terminate` it without asking.
- `DJ Track Tool.exe` (source `launcher/App.cs`, built by `launcher/build.ps1` during setup, not committed) is the app's
  own window. Tested: start, playback, file picker, Show in Explorer, analysis through WSL.
- Run for real on generated tracks: Beat This!, Essentia (24/24 known keys), genre/mood models, allin1 (with everything else 12-15 s a track on an RTX 4070 Ti, 3 min on
  CPU). **Not run yet:** Soulseek search/download (needs the user's login), real music.

## Next steps
1. `get` with a real login; `analyze` on copies of real tracks.
2. Check the exports actually import: Rekordbox XML, Traktor NML (FlexiGrid needs Traktor Pro 4),
   Serato tags, Engine m.db (back it up; Engine must be closed).

## Traps already hit
- NATTEN's ready-made wheels are on a site with an expired certificate: setup builds it from PyPI, and it needs
  `-fopenmp` or it runs on one core. Hugging Face's xet downloads can hang in WSL (`HF_HUB_DISABLE_XET=1`).
- Newer torchaudio can't open files without TorchCodec: pass samples to Beat This!, not a path.
- From .NET use 127.0.0.1, not localhost (IPv6 is tried first and costs 2 s).
- Test configs must also override `export.rekordbox_xml` and `traktor_nml`, not just `music_dir`.

- The server needs `allow_reuse_address` on Linux: a window closed mid-song leaves a stuck connection, and without it the
  app couldn't be opened again ("Address already in use").
- Steps that run side by side fight over CPU threads: keep the thread limits in `backends.py` and `sections_worker.py`.
- `wslpath` starts a process: per folder (cached), never per track.

## The app
- `ui/server.py` stdlib HTTP server on 127.0.0.1; every /api call needs the page's token, files are only
  reachable by track id. `ui/jobs.py` runs one job at a time through the same functions as the CLI;
  `util.progress()` marks steps and is where a job can be stopped. `ui/settings.py` whitelists settings.
- `static/`: no build step. `app.js` (virtual list: ~30 row nodes whatever the library size), `wave.js` (canvas overview +
  zoomed strip), `text.js` (all wording). Draws only while playing or when something changed.
- The user rejected the first UI (liquid glass, lens on the waveform): they want usability, efficiency and speed over looks.
  Flat, dense, square, keyboard-driven. Must stay fast with 4,000+ songs.
- `ui/library.py`: `library/index.json` holds the list fields, so opening doesn't read every analysis. Raise `INDEX` when
  `_summary` changes. `ui/jobs.py`: tags per track right away, library files every `LIBRARY_EVERY` tracks and at the end,
  unfinished jobs in `library/queue.json`.
- `sections_worker.py` runs in allin1's environment (Python 3.10) and stays open during a job: All-In-One + Beat This! on
  the graphics card. It replaces NATTEN with plain PyTorch there (checked: differences below 4e-6), falls back to the CPU.

## Design decisions (keep these)
- Runs inside WSL because Essentia (key/genre/mood) has no Windows build and allin1 needs NATTEN.
  djtool.bat → `wsl -d <distro> -e bash ./run.sh` → ~/.djtool/venv. allin1, yt-dlp, spotDL are
  separate `uv tool` installs (allin1 pins torch 2.1.2, cu121 with an NVIDIA card, + natten 0.15.1 CPU).
- User prefers existing tools over rebuilding: Sockseek, yt-dlp, spotDL, ffmpeg, fpcalc/AcoustID,
  fakeflac-go, Beat This!, All-In-One, Essentia, mutagen, pyrekordbox. Own code only where no
  library exists: tempo.py (beats → variable grid), Serato/Traktor/Engine encoders, ranking,
  key smoothing, energy/drop detection.
- All exporters use the same grid rule: tempo between markers = whole beats between them
  (`tempo.effective_bpm`), so every program shows the same grid.
- Energy is 3 levels (Low/Medium/High). Drops are found bar by bar (bass jump that stays loud),
  then snapped into sections. Hot cues always include drops.
- Volume = ReplayGain 2.0 tags + LUFS (ffmpeg loudnorm); audio is never changed.
- Metadata: downloads trust MusicBrainz/link; the user's own files keep their tags and only fill gaps.

## Unverified details to check against real files
- Sockseek `--print json-all` output shape (parser is tolerant) and `slsk://user/path` link input.
- Serato Markers2/BeatGrid in FLAC/M4A; Engine blob layouts (from libdjinterop); Traktor
  MUSICAL_KEY mapping (0–11 major C..B, 12–23 minor) and `<GRID BPM>` per marker.
- Essentia model URLs (feature-extractors/discogs-effnet, classification-heads/*).
