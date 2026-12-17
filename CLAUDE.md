# DJ Track Tool — notes for Claude Code

Python tool for a DJ on Windows. Paste a link (YouTube/Spotify/SoundCloud/Bandcamp) or
"Artist - Title" → find the best copy on Soulseek → verify it → analyze → write metadata for
Serato, Rekordbox, Traktor and Engine DJ. See README.md for the user-facing description.

## Status (2026-12-16)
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

## Tempo (`tempo_search.py` finds the stretches, `tempo.py` makes the grid)
- Built and measured on the user's osu! maps (`.osu` [TimingPoints] = correct BPM and offset; https://osu.ppy.sh/wiki/osu!_File_Formats/Osu_(file_format)).
  Never put osu! audio or maps in the repo. Hits are 24 ms later than the map's lines (how osu! decodes MP3s), constant.
- Result, 826 one-tempo songs / 231 with several, half of them never used for tuning: BPM right 98% / 81%, beats within 35 ms of the map 97% / 88%,
  one-tempo songs shown as such 98%. False offset changes: 7 in about 800 songs (they were in 5.6% of them).
- User's requirements: Breakthru = one tempo (155). INCAЯNATE = 130 all through (130 and 260 are the same BPM) with three real offset changes,
  one at 1:58. `_same_offset` joins parts with the same tempo unless the beat is clear on both sides and really moves (`_moved`). The user
  wants those changes found, but no false ones: check with INCAЯNATE and the plain osu! songs before touching the limits.
  Every stretch has its own offset; where two don't meet, one beat of odd length joins them (`_join`).
- BPMs are folded to 100-200 (`analysis.bpm_range`; the old default [70, 180] in a config.yaml is ignored). Up to 125 BPM, the tracker counting double
  anywhere means the song is twice as fast (`_with_double`): 105 was 210 in nearly every map. Nothing else switches between half and double.
- The tracker is sensitive to volume: it gets mono * 1.414 (`LOUD`), like in the benchmark. The analysis WAV is at half volume so loud songs don't clip;
  every reader multiplies it back (`read_mono`, `sections_worker.read`, `load_mono`).
- `shares()`: tempos under 5% (`SMALL`) are "Others", don't count for matching, the BPM filter or "variable".
- Weak: ramps that change every few beats (end of Multigenre Smackdown), downbeats weren't measured.

## Finding the song behind a link (`links.py`, `resolve.py`, `identify.py`)
- `links.is_list` decides by the address alone. Lists: Spotify's embed page (100 songs at most, then spotDL, minutes), yt-dlp --flat-playlist, oEmbed
  for the names and covers SoundCloud and Spotify leave out.
- `identify.named` returns how it knows: link, database, sound (AcoustID key), ai (Gemini key, then Claude), guess. ai and guess give the user a warning.
  Tried on 72 real uploads: wrong ones were nearly all "guess". Gemini and Claude are **not seen working yet** (no key, not logged in).
- The day of a YouTube upload is never used as a release date (`_facts`); SoundCloud's only when the uploader is the artist.
- Claude runs through Windows' `claude.exe` from WSL with WebSearch as its only tool; the upload's text and comments are untrusted.
- `util.ytdlp` tries Stacher's yt-dlp.exe (`~/.stacher`, the user's own app) when ours fails.

## Song info and lossless files (`online.py`, `lossless.py`, `pipeline.fetch`)
- `online.fits` has to accept name, artist, version and length; nothing is better than a wrong album. iTunes: one question per 3 s.
- Lossless sources are only places allowed to give files away. Not built, on purpose: ripping Spotify/Tidal/Qobuz/Deezer (the user asked for
  Flacora; it takes paid streams without an account). Nothing lossless: the link's own audio plus a warning and shop links.
- YouTube gives AAC ~128 kbps. Never convert that to FLAC. Opus becomes MP3, because Serato and Rekordbox can't open it.

## Keeping the PC quick
- `util.gentle` works per thread and everything started from it. numpy's BLAS ignores it, so `__init__.py` limits its threads: without that one
  step took all 20 cores. Essentia runs in `backends.listener`, a process that ends with the last job (the app went from 1.4 GB to 120 MB).

## The user's own tags (`originals.py`)
- Saved per song in `library/originals` before the first change; no copy, no change. Own Serato cues/loops and a locked grid are
  kept, own comment goes behind `||`. "Own" = differs from the hash/text remembered in `written`. Found the hard way: the tool used to wipe them.

## Editing and deleting (`edits.py`, `server.change_tracks`)
- `bpm` and `key` can be edited too: they change the grid/keys and run `export_file`. Several tempos: only half or double (`tempo.with_bpm`).
- Double-click on anything with `data-field` edits it in place (list, deck, side panel); double-click elsewhere in a row plays.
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
