# curator

Checks and fixes metadata for a media library of music, TV episodes,
and/or movies. It can also rip discs into the library, hand-edit tags,
and normalize, convert or rename files.

Folder names are trusted for artist/album, show/season, and movie
series. Titles come from online lookups; filenames are used to find
each file's match:

- **Songs:** the leading track number and the title after it.
  Songs in `Disc N` folders are numbered per disc and get a
  `discnumber`; other albums are numbered across the whole album, even
  if filenames number them per disc (`1-01 Song`, or numbers that
  restart).
- **Episodes:** the "S02E07"-style number and the title after it.
- **Movies:** the title and its "(2001)"-style year.

If a lookup finds no match, the filename's track or episode number is
queued instead, as is a movie's title and year.

Some examples of possible formats:

```
Music/Eagles/Hotel California/03 Life in the Fast Lane.mp3
Music/Eagles/Hotel California/Disc 2/01 Bonus.mp3
TV/Futurama/Season 02/S02E07 A Head in the Polls.mp4
Movies/Harry Potter/Harry Potter and the Sorcerer's Stone (2001).mkv
```

## Setup

```sh
sudo apt install ffmpeg
pip install -r requirements.txt
pip install pytest && pytest tests   # optional
```

For `rip`, also install the disc tools and join the `cdrom` group (then
log out and back in):

```sh
sudo apt install handbrake-cli libdvd-pkg cdparanoia flac \
  libcdio-utils eject
sudo dpkg-reconfigure libdvd-pkg
sudo usermod -aG cdrom "$USER"
```

Environment variables:

| Variable | Description | Default |
|---|---|---|
| `CURATOR_MUSICBRAINZ_CONTACT` | Your email or URL, required by MusicBrainz. Without it, scan skips MusicBrainz lookups and album art, and `rip` names CDs from CD-Text. | unset |
| `CURATOR_TMDB_API_KEY` | TMDB API key for movie lookups. Without it, movie titles come from filenames. | unset |
| `CURATOR_OPENSUBTITLES_API_KEY` | OpenSubtitles API key, needed for `scan --subs`. | unset |
| `CURATOR_OPENSUBTITLES_USERNAME` / `_PASSWORD` | Optional OpenSubtitles login, for a higher daily download quota. | unset |
| `CURATOR_RIP_PRESET` | HandBrake preset for ripped videos. | `Fast 720p30` |
| `CURATOR_RIP_VIDEO_FORMAT` | Container for ripped videos. | `mkv` |
| `CURATOR_RIP_AUDIO_FORMAT` | `flac` or `wav` for ripped CDs. | `flac` |
| `CURATOR_RIP_EJECT` | Eject each disc when its rip finishes. | `true` |
| `CURATOR_MIN_MOVIE_LENGTH` | Minutes a folder's median video must run to be tried as movies before a TV season. | `60` |
| `CURATOR_MIN_VIDEO_LENGTH` | Minutes a DVD/Blu-ray title must run to be ripped. | `8` |
| `CURATOR_RIP_POST_CMD` | Command run after each rip, as `CMD DIR video\|audio\|data`. | unset |

## Basic Workflow

```sh
curator scan /library               # look up metadata, queue changes
curator check                       # flag suspicious entries
curator apply /library --dry-run    # preview changes
curator apply /library              # write the queued metadata to /library
```

### Scan

`curator scan <root> [queue]` walks the library and fetches metadata for
songs, TV shows, and movies using [MusicBrainz][musicbrainz],
[TVmaze][tvmaze], and [TMDB][tmdb], respectively.
A folder of videos
whose median runtime is under `CURATOR_MIN_MOVIE_LENGTH` is tried as a
TV season first, then as movies; longer ones the other way round.

Changes are written to a YAML queue (default `tmp/changes.yml`,
relative to the current directory), with the old value as a comment.
Album art and subtitles, if requested, are saved under `tmp/art` and
`tmp/subtitles`, with a folder structure mirroring root.

If a scan is interrupted, run it again to continue where it left off:
files already queued, and folders marked `# unchanged` (already
correct), are skipped. Delete the queue to start over.

Edit the queue before applying: delete a field to skip that change, an
entry to skip that file, or a downloaded file to skip it too. Each
entry's `type` (song, episode, or movie) isn't written to the files; it
just tells `check` which checks to run.

Options:

| Option | Description | Default |
|---|---|---|
| `--fields FIELDS` | Only check these comma-separated fields: `album`, `artist`, `discnumber`, `genre`, `title`, `tracknumber`, `show`, `season`, `episode`, `series`, `year`. Skips art and subtitle downloads. | all fields |
| `--only PATH` | Only scan this folder inside root, relative to root or as a path. Every file in it is queued, even if already correct. | whole library |
| `--art` | Download missing album art to an `album.jpg` for each album. Needs `CURATOR_MUSICBRAINZ_CONTACT`. | off |
| `--subs [LANG]` | Download missing subtitles in LANG as OpenSubtitles codes it, e.g. `fr` or `pt-BR`. Needs `CURATOR_OPENSUBTITLES_API_KEY`. | off; `en` if no LANG |

### Check

`curator check [queue]` looks for likely mistakes in the queue, offline.
For each warning, choose to fix it in your editor (`$EDITOR`, then the
check re-runs), skip it, or always skip it (marks the line `# OK`).

All types:

- A field is null (couldn't be determined) or blank.
- A number field (track, disc, season, episode, year) isn't an
  integer.
- Two files in a group were given the same title.
- The filename matches neither the new title nor the new number (or
  year, for movies). A song's filename number may count per disc or
  across the album.

Songs (grouped by folder, so each "Disc N" folder on its own):

- Only some songs got a new track number, or the numbers skip some.
- Two songs share a track number, or disagree on the total ("3/12").
- A track or disc number is 0, or a track number is higher than the
  number of songs queued.
- The title starts with its own number (e.g. "19 - 2000" at track 19).
- Songs disagree on album, genre or disc number.
- The artist doesn't start with the artist folder's name (featured
  artists are fine).
- The title nearly matches the artist.

Episodes (grouped by folder):

- Only some episodes got a new number, or the numbers skip some.
- Two episodes share a number, or one is 0 or higher than the number
  of episodes queued.
- The title starts with its own episode number.
- Episodes disagree on show or season.
- An "S01E03"-style filename names a different season.
- The title nearly matches the show.

Movies (grouped by folder):

- Movies disagree on series.
- The year is before 1870 or more than two years from now.

### Apply

`curator apply <root> [queue]` writes the queue's fields to each file's
tags, copies album art from `tmp/art` into album folders, and embeds
subtitles from `tmp/subtitles` (as a sidecar `.srt` for containers
that can't hold them). Existing album art and subtitles are kept.
`apply` refuses a queue scanned from a different root.

Use `--dry-run` to preview what would change without changing anything.

### .curignore Files

A `.curignore` file in a library's root works like a `.gitignore`
([syntax][gitignore]): every step ignores the files it matches.

## Other Steps

- `tweak <path>`: open the current tags of a file, or every media file
  in a folder, in `$EDITOR` (in the same layout as the queue). Save and
  quit to write the fields you changed. Use `--dry-run` to preview.
- `rip <root>`: listen for discs and rip each one into root as it's
  inserted, until you press `q` or Ctrl+C. DVDs/Blu-rays are encoded
  with HandBrakeCLI (every title at least `CURATOR_MIN_VIDEO_LENGTH`
  long, minus any "Play All" of the others), audio CDs
  ripped with cdparanoia into `Artist/Album/`, and other discs imaged to
  `.iso`. Discs that get the same name share its folder as `Disc 1`,
  `Disc 2`, etc. Unfinished rips wait in `<root>/.inprogress` and resume
  when the disc is reinserted. Logs go to `tmp/rip.log` and `tmp/rip/`.
- `normalize <root>`: even out the loudness of all audio files, to
  -16 LUFS by default (`--lufs` to change). Each song is measured, then
  given one fixed gain (two-pass loudnorm), keeping its dynamics and
  sample rate. Songs too short or quiet to measure are left alone.
- `convert <root> <from> <to>`: re-encode audio or remux video from
  `<from>` format to `<to>`, keeping tags. Examples:
  - `convert . wma mp3`
  - `convert . avi mkv`
- `rename <root>`: rename files based on their tags. Examples:
  - `rename . --songs "%num - %title"` -> "01 - Song Title.mp3"
  - `rename . --episodes "S%seasonE%episode - %title"` ->
    "S01E01 - Episode Title.mkv"
  - `rename . --movies "%title (%year)"` -> "Movie Title (2000).mkv"
  - `rename . --seasons "Season %season"` -> "Season 01"

  The extension is kept unless the template uses `%ext`; `rename -h`
  lists every placeholder.

`normalize`, `convert` and `rename` accept `--only PATH` to work on one
folder inside root, and `--dry-run` to preview.

[musicbrainz]: https://musicbrainz.org/doc/MusicBrainz_API
[tvmaze]: https://www.tvmaze.com/api
[tmdb]: https://developer.themoviedb.org/docs
[gitignore]: https://git-scm.com/docs/gitignore#_pattern_format
