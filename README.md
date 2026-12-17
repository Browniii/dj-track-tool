# DJ Track Tool

Paste a link (YouTube, Spotify, SoundCloud, Bandcamp…) or `Artist - Title`, and it:

1. **Works out which song it is**, also when the uploader isn't the artist or the title is a mess: the site's own data, then music databases, the sound, and an AI with web search as the last resort.
2. **Finds a lossless copy**: the link itself, Internet Archive, Jamendo, Bandcamp, SoundCloud (only files their artists give away) and Soulseek. The right version and the right length. If there is none, it takes the link's own audio, tells you, and shows where to buy the song.
3. **Double-checks it** before keeping it:
   - fingerprint vs. the link's own audio (Chromaprint)
   - AcoustID/MusicBrainz identity
   - length
   - fake-FLAC / upscaled-MP3 detection (fakeflac-go)

   If a file fails, it tries the next result.
4. **Analyzes it**:
   - beatgrid with **tempo changes** (Beat This!)
   - **song sections** like intro/verse/chorus/break (All-In-One), with **drops** found and cued
   - **key per section**, so key changes show up (Essentia)
   - **energy: Low / Medium / High** for the track, plus energy per section
   - **genre (up to 4 per song) and mood** (Essentia Discogs-EffNet models + MusicBrainz, Last.fm, Discogs)
   - **volume level** (LUFS loudness, measured with ffmpeg)
   - **clean metadata**: tidy title with mix name ("Extended Mix"), remixer, album, year, label, catalog number, ISRC
5. **Writes it for your DJ software**:
   - tags: BPM, key, genre, mood, energy (also in Grouping), comment with sections/drops/keys, ReplayGain, clean metadata, official cover art
   - Serato: dynamic beatgrid + section cues in the file's own tags
   - Rekordbox: XML with dynamic grid, memory cues and hot cues
   - Traktor: NML with FlexiGrid markers + cues
   - Engine DJ: grid and cues written into its database

Double-click `DJ Track Tool.exe` for the app, or use `djtool.bat` from the command line.

It also works on music you already have (`analyze`), and can re-check files (`check`).

## Install (Windows)

The analysis tools (Essentia, All-In-One) only install cleanly on Linux, so the tool runs inside **WSL** (Ubuntu on Windows). You still use it from Windows.

1. Double-click **`Setup.bat`**. It installs Ubuntu if needed, all the analysis tools, and builds `DJ Track Tool.exe`. If it asks for a restart, restart and run it again.
2. Double-click **`DJ Track Tool.exe`**, open **Setup** (top right) and choose your music folder. Everything else there is optional and free: Discogs, AcoustID, Last.fm, Jamendo, Gemini and Soulseek. Each has a link to get the key and a *Test* button. The same settings are in `config.yaml`.
3. The end of the Settings page (or `djtool.bat doctor`) shows what's working.

Setup is safe to run again. Doing so updates everything.

## The app

Double-click **`DJ Track Tool.exe`** (keep it in this folder; make a shortcut for the desktop or taskbar). Paste one or more links (or drop one in), or add files and folders you already have.

- **Playlists, albums and sets** (YouTube, Spotify, SoundCloud, Bandcamp) first show their songs with covers: take one, some or all. Songs you already have are marked. One song that fails never stops the rest, and *Activity* lists afterwards which ones to look at, with their links.
- **Downloads go first:** a long analysis pauses between two songs to let a download through.
- **Your PC stays quick:** work runs at low priority on at most half of the processor. *Settings → Speed* changes that.
- The list is built for big libraries: search, sorting and scrolling stay instant with 5,000 songs. Filter by text, BPM range, key or energy; click a column to sort. Put words in "quotes" to find them exactly.
- The top strip shows the beats and bar numbers around the playhead: drag it to scrub, use the mouse wheel to zoom. Click the overview or a section below it to jump there.
- **Quality** column: `Fake FLAC?` in red means high frequencies are missing, so the file was probably an MP3 before. Click the column to put those on top, or search for `fake`. It's a hint, not proof: it misses some fakes (AAC, Opus, V0 MP3) and can be wrong about old or very dull recordings.
- **Click a song** to open its details on the right: the cover and three tabs. *BPM and sections* has a pie chart with how much of the song has which BPM (under 5% goes into *Others*), every place where the beat changes, also to a new offset with the same BPM, and the sections. *Song* has all tags, *File* the format and checks. Half and double are one BPM (130 = 260). Click a BPM or section to jump there.
- **BPM** shows the most common one; `160 +1` means one more BPM in that song. With a `?` the tool isn't sure.
- **Your own work is safe:** before a file is changed for the first time, its tags, comment and Serato cues are saved. Cue points you set yourself are never replaced, and your comment stays behind the tool's. *Right-click → Put original tags back* undoes everything (covers the tool added stay).
- **Each section** shows its BPM and key under the waveform and in the details.
- **Long names and genres** take two lines, hovering shows all of it, and you can drag the column edges (double-click resets them).
- **Closing the window** stops everything. Unfinished songs go on the next time you open it.
- **After an update**, songs analyzed by an older version are updated when you open the app. With more than 25 of them, *Update songs* appears above the list instead, because that can take hours.
- **Edit**: double-click a title, artist, BPM, key, genre or any field in the details (F2 or right-click edits several at once). It is saved in the file, and analyzing again never undoes it. A song with several BPMs can only be doubled or halved.
- **Remove or delete:** Del takes a song off the list and leaves the file alone, with *Undo*. Shift+Del moves the file to the Windows Recycle Bin, after asking.
- **Several songs at once:** Ctrl+click, Shift+click or Ctrl+A, then right-click.
- **Missing album, year or label?** *Look up info* (Song tab or right-click) asks iTunes, Deezer, MusicBrainz, Discogs, Bandcamp, SoundCloud and YouTube. For one song you tick what to take over; for several it only fills what's empty.
- **No cover?** *Right-click → Find cover* searches again for that song.
- **Right-click** a song for: play, what mixes with it, everything by that artist, copy its name, Show in Explorer, details, check quality, analyze again.
- **Mixes with this** shows only tracks with a matching key and a tempo within 6%. BPMs with less than 5% of a song don't count.

| Key | Does |
|---|---|
| `Space` / `Enter` | play or pause / play the selected track |
| `↑` `↓` `PgUp` `PgDn` `Home` `End` | move through the list |
| `←` `→` | previous / next section |
| `D` | next drop |
| `,` `.` | 5 seconds back / forward |
| `M` | Mixes with this |
| `Ctrl+F` or `/` | search, `Esc` to leave |

**Adding a whole library:** *Add folder* takes thousands of files. Songs that were analyzed before are skipped, tags are written song by song, and an unfinished job continues the next time you open the app. Closing the window doesn't stop a running job.

The app runs only on your PC (`127.0.0.1:8765`) and stops by itself about a minute after you close the window. All its words are in `djtool/ui/static/text.js`.

## Command line

```bat
djtool.bat get "https://www.youtube.com/watch?v=..."
djtool.bat get "Bicep - Glue" "https://open.spotify.com/track/..."
djtool.bat get -f wanted.txt                 :: one link/query per line
djtool.bat analyze "D:\Music\To Sort"        :: files you already have
djtool.bat show "D:\Music\track.flac"        :: sections, drops, keys, energy
djtool.bat show --drops-only                  :: every analyzed track that has drops
djtool.bat check "D:\Music\track.flac" --link "https://youtu.be/..."
djtool.bat export -t rekordbox traktor       :: rebuild library files
```

## Getting it into each DJ program

| Software | What you get | How |
|---|---|---|
| **Serato** | dynamic beatgrid, 8 colored section cues, BPM lock | Written into the files. Just load them. |
| **Rekordbox** | dynamic grid (TEMPO per region), memory cues + hot cues, key, genre | Preferences → Advanced → Database → *rekordbox xml* → pick `rekordbox.xml`. Then in the tree: *rekordbox xml* → playlist **DJ Track Tool** → import. Grids from XML apply to tracks that aren't in your collection yet. |
| **Traktor** | FlexiGrid markers (Traktor Pro 4), cues, key | File → Import Another Collection → `traktor.nml`. Traktor 3 keeps only one tempo. |
| **Engine DJ** | dynamic grid, section hot cues on empty pads | Add the tracks in Engine once, close Engine, add `engine` to `export.targets` and run `djtool.bat export`. A backup of `m.db` is made each time. |
| **Anything else** | BPM, key (Camelot/Open Key/musical), genre, mood, comment, cover art | Standard tags. |

The comment tag looks like `High | 8A→9A | 0:00 Intro 8A, 0:31 Build 1 8A, 0:46 DROP 1 8A, 1:47 Break 1 9A…`
and `show` prints:

```
  Bicep - Glue (Extended Mix)
  130 BPM | 8A | Energy High | -8.1 LUFS
      0:00  Intro        8A   ##
      0:30  Build 1      8A   #####
      0:44  Drop 1       8A   ##########  <-- DROP
      ...
```

Hot cues (8 pads) always include the drops; every section also gets a memory cue in Rekordbox.

**Energy** mixes Essentia's mood models (danceable, aggressive, party, relaxed) with tempo and loudness. Change the `energy.high` / `energy.low` settings if your library leans one way.
**Drops** are found bar by bar: the downbeat where the bass comes in hard and stays among the loudest parts of the track. Without All-In-One, the 16-bar blocks are named by energy (Intro, Build, Drop, Break, Main, Outro).
**Volume** is stored as ReplayGain 2.0 tags and a LUFS value; the audio isn't changed. Rekordbox, Serato and Traktor use their own auto-gain; players like Mixxx, VirtualDJ and foobar read ReplayGain.
**Metadata** for downloads trusts MusicBrainz and the link over the uploader's tags. For your own files it keeps what you have, fixes formatting, and fills in what's missing.

## How the checks decide

A download is **rejected** if any of these fail:
- it doesn't decode
- its length is off (longer is allowed for extended mixes)
- its fingerprint matches a different song
- it doesn't match the link's audio
- it's a lossless file with a cut-off spectrum

It's **accepted with a warning** if nothing could confirm the identity, for example an underground track with no AcoustID entry and a link with no audio. Every decision is logged in `~/djtool-data/logs/djtool.log` and saved per track in `~/djtool-data/downloads/`.

## Tools used

| Job | Tool |
|---|---|
| Soulseek | [Sockseek](https://github.com/fiso64/sockseek) (formerly sldl) |
| Links | [yt-dlp](https://github.com/yt-dlp/yt-dlp) (if it fails, the one of [Stacher](https://stacher.io) if that's installed), [spotDL](https://github.com/spotDL/spotify-downloader) |
| Decode/convert | [FFmpeg](https://ffmpeg.org) |
| Fingerprints | [Chromaprint/fpcalc](https://acoustid.org/chromaprint), [AcoustID](https://acoustid.org), [pyacoustid](https://github.com/beetbox/pyacoustid) |
| Fake lossless | [fakeflac-go](https://github.com/drichline/fakeflac-go) |
| Beats | [Beat This!](https://github.com/CPJKU/beat_this) |
| Sections | [All-In-One](https://github.com/mir-aidj/all-in-one) |
| Key, genre, mood | [Essentia](https://essentia.upf.edu) + [Essentia models](https://essentia.upf.edu/models.html) |
| Database tags | [MusicBrainz](https://musicbrainz.org), [Last.fm](https://www.last.fm/api), [Discogs](https://www.discogs.com/developers) |
| Cover art | link artwork, [Cover Art Archive](https://coverartarchive.org), iTunes Search, Deezer |
| Tags | [mutagen](https://github.com/quodlibet/mutagen) |
| Rekordbox XML | [pyrekordbox](https://github.com/dylanljones/pyrekordbox) |

The project's own code covers what no library does:
- turning beat times into tempo-change grid markers
- one tempo or several: many possible grids are fitted to the hits in the sound and the best way through the song wins. Checked against about 1,050 osu! maps, whose BPM and offset are set by hand: 98% of the BPM right in songs with one tempo, 80% in songs with several
- sections always start on a bar line of the grid
- artist and title from YouTube texts: checked with iTunes and Deezer, then Claude with web search as a last resort (optional, needs Claude Code logged in)
- per-section key smoothing
- result ranking
- the Serato tag encoder (FLAC/M4A too)
- the Traktor NML writer
- the app window
- the Engine DJ beatgrid/cue blobs

The Engine blobs follow [libdjinterop](https://github.com/xsco/libdjinterop) and the Serato formats follow [serato-tags](https://github.com/Holzhaus/serato-tags).

## Notes

- Essentia's models are CC BY-NC-SA (non-commercial use).
- Soulseek allows one connection per account. Quit Nicotine+ or SoulseekQt before downloading, or give this app its own account.
- Only download music you have the right to.
- Speed: about 12 to 15 seconds a song with an NVIDIA graphics card (measured on an RTX 4070 Ti), so 4,000 songs take roughly 15 hours. Without one, finding sections takes about 3 minutes a song; *Settings → Sections → 16-bar blocks* skips that step. Setup picks the right version by itself.
- Tests (inside WSL, from the project folder): `~/.djtool/venv/bin/pytest tests`
