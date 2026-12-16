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
  CPU). **Not run yet:** a Soulseek download. Real music: two songs.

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

- A test config needs its own `library_dir` too, or test songs end up in the user's real library (happened once).

## Tempo (`tempo.py`)
- The tracker answers in 20 ms steps and wanders in breakdowns. So: one tempo fitted over the whole song and aligned to the hits
  (`attacks`, `_align`); several tempos (`_stretches`, `_follow`) only win in `_best_grid` when they score clearly better.
- Measured on generated songs: 23 steady tempos 80-175.5 all within 0.02 BPM, grid within 1 ms (7 ms when 127.98 is rounded to 128).
  Changing tempos: 7 of 8 right; a jump 100 to 150 is read as 100 and marked "not sure". Real music: only two songs so far
  (155.00 and 130.00, one tempo each; the old version gave 119 and 55 markers).
- INCAЯNATE: the user says it has several BPMs. Measured: one 260 pulse all the way through (the beats stay within 20 ms of it) while the drums
  switch between 130, 260 and faster rolls. Ask for times and BPMs before changing the detector for it.
- Confidence is in `Analysis.tempo` and shows as `?` in the list.

## Finding the song in a YouTube video (`identify.py`)
- YouTube's music details, then title/description splits checked with iTunes/Deezer, then Claude, then the best guess.
- Claude runs through Windows' `claude.exe` from WSL with WebSearch as its only tool; the video's text is untrusted.
  **Not seen working yet:** Claude Code on this PC isn't logged in.

## The user's own tags (`originals.py`)
- Saved per song in `library/originals` before the first change; no copy, no change. Own Serato cues/loops and a locked grid are
  kept, own comment goes behind `||`. "Own" = differs from the hash/text remembered in `written`. Found the hard way: the tool used to wipe them.

## Editing and deleting (`edits.py`, `server.change_tracks`)
- Edits go straight to the file and don't wait in the job queue; `Runner.files` keeps them and a job from writing at the same time. They are
  stored in `Analysis.edits` ({now, was}) and put on top of every new analysis. *Put original tags back* drops them.
- Remove moves the analysis to `library/removed` (Undo). Delete only ever uses the Recycle Bin (`desktop.recycle`): drives that aren't
  "Fixed" are refused, because Windows would delete there for good.
- Headless page tests: wait for things, not a fixed time. Right after the start the covers take the browser's connections.

## Soulseek on this PC
- 0 results was NOT the account, Nicotine+ or Sockseek: login is answered, then every packet is dropped (ss: retransmits, nothing
  acknowledged), from Windows and WSL alike. The network most likely blocks it. Needs a test on another network.

## Fake lossless
- fakeflac-go only sees a cutoff: on test audio it flagged MP3 128-320 but missed V0, AAC 256 and Opus 160, and it flags dull
  lossless audio. lossprint (Hugging Face, MIT, 5.7 MB ONNX) claims to catch those; the user hasn't been asked/agreed to download it yet.

## The app
- Closing the window posts `/api/quit` (needs the header `X-App-Window`): the port is freed first, then the running step is finished,
  and unfinished jobs stay in `queue.json`. The .exe itself ends servers too old for that. Without the .exe: 45 s without a page.
- `launcher/build.ps1` renames an open .exe to `.exe.old`; the new one deletes it at its next start.
- Before that a closed window left the server up, and static files are read from disk: after code changes an old server showed a new page
  (missing covers, old tempo results). Now `App.outdated()` compares file times when the page opens and `restart()` execs itself.
- Raise `Analysis.version` when results get better: up to `AUTO_UPDATE` (25) old songs are then updated when the app opens, more only
  through the button "Update N songs". (Only a button wasn't enough: the user saw the old BPM in the new app and took it for the old version.)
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
