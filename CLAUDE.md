# DJ Track Tool — notes for Claude Code

Python tool for a DJ on Windows. Paste a link (YouTube/Spotify/SoundCloud/Bandcamp) or
"Artist - Title" → find the best copy on Soulseek → verify it → analyze → write metadata for
Serato, Rekordbox, Traktor and Engine DJ. See README.md for the user-facing description.

## Status (handed over from a Claude chat, 2026-12-15)
- All code written; 40 tests pass with ML libraries stubbed (`pytest tests`).
- **Never run on this PC yet.** Setup.bat / setup/setup.sh have not been executed — expect
  install problems (WSL, uv, NATTEN/allin1, essentia-tensorflow, Sockseek/fakeflac-go downloads).
- **Not on GitHub yet.** The user wants a **public** repo named `dj-track-tool` on account
  `Browniii`. This folder is not a git repo yet: `git init`, commit, create the repo
  (e.g. `gh repo create Browniii/dj-track-tool --public --source . --push`).

## Next steps
1. Publish to GitHub (above). Don't commit config.yaml (it holds the Soulseek password; it's gitignored).
2. Run Setup.bat (installs Ubuntu in WSL if needed, then setup/setup.sh inside it), fix whatever breaks.
3. `djtool.bat doctor`, then try `djtool.bat analyze` on a few real tracks and `djtool.bat show`.
4. Check the exports actually import: Rekordbox XML, Traktor NML (FlexiGrid needs Traktor Pro 4),
   Serato tags, Engine m.db (back it up; Engine must be closed).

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
