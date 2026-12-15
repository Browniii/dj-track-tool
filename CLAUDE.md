# DJ Track Tool — notes for Claude Code

Python tool for a DJ on Windows. Paste a link (YouTube/Spotify/SoundCloud/Bandcamp) or
"Artist - Title" → find the best copy on Soulseek → verify it → analyze → write metadata for
Serato, Rekordbox, Traktor and Engine DJ. See README.md for the user-facing description.

## Status (2026-12-15)
- Published: https://github.com/Browniii/dj-track-tool (public). D: is exFAT, so git needs
  `safe.directory` for this folder (set per command with GIT_CONFIG_* env vars, not globally).
- The app (`djtool ui`, `djtool/ui/`) is built and tested on Windows with generated tracks.
- Real Beat This! runs were right on tempo and drops. Essentia, allin1, Sockseek, fakeflac-go: **never run yet**.
- WSL + Ubuntu are installed but need a **Windows restart** before they start.

## Next steps
1. After the restart: run Setup.bat again (installs everything inside Ubuntu), fix whatever breaks.
2. `djtool.bat doctor`, then `djtool.bat analyze` on a few real tracks and `djtool.bat` for the app.
3. Check the app from WSL: localhost forwarding, Edge window, file pickers, Show in Explorer (`ui/desktop.py`).
4. Check the exports actually import: Rekordbox XML, Traktor NML (FlexiGrid needs Traktor Pro 4),
   Serato tags, Engine m.db (back it up; Engine must be closed).

## The app
- `ui/server.py` stdlib HTTP server on 127.0.0.1; every /api call needs the page's token, files are only
  reachable by track id. `ui/jobs.py` runs one job at a time through the same functions as the CLI;
  `util.progress()` marks steps and is where a job can be stopped. `ui/settings.py` whitelists settings.
- `static/`: no build step. `glass.js` (refraction via SVG displacement in backdrop-filter, Chromium only),
  `field.js` (WebGL light), `wave.js` (waveform + lens), `text.js` (all wording), `app.js`.
- The user asked for liquid glass: rounded and refractive. One accent color, taken from the track's key.

## Design decisions (keep these)
- Runs inside WSL because Essentia (key/genre/mood) has no Windows build and allin1 needs NATTEN.
  djtool.bat → `wsl -d <distro> -e bash ./run.sh` → ~/.djtool/venv. allin1, yt-dlp, spotDL are
  separate `uv tool` installs (allin1 pins torch 2.1.2 + natten 0.15.1 CPU).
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
