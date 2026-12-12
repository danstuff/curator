# curator

Checks and fixes metadata for a media library of music, TV episodes and
movies, mixed together and nested to any depth.

## How scan reads a library

`scan` walks root depth-first and scans each folder that directly holds
media as one unit:

- **Mostly audio**: an album. Its parent folder is the artist. Track
  titles, numbers, featured artists and genre come from MusicBrainz;
  album art from the Cover Art Archive.
- **Mostly video**: a TV season (parent folder = show, looked up on
  TVmaze) or a movie series (each file a movie, looked up on TMDB).
  Folders with more than `--season-threshold` videos (default 8) try
  TVmaze first, then TMDB; smaller folders try TMDB first. A lookup
  fails if it matches fewer than half the folder's videos. If both
  fail, the first kind tried is used, with titles from filenames.

Folder names are trusted for artist/album, show/season and series. For
example:

```
Music/Eagles/Hotel California/03 Life in the Fast Lane.mp3
Music/Eagles/Hotel California (Disc 2)/01 Bonus.mp3
TV/Futurama/Season 02/S02E07 A Head in the Polls.mp4
Movies/Harry Potter/Harry Potter and the Sorcerer's Stone (2001).mkv
```

## Setup

```sh
sudo apt install ffmpeg
pip install pyyaml pathspec mutagen musicbrainzngs pillow
pip install pytest && pytest tests   # optional
```

Environment variables:

- `CURATOR_MUSICBRAINZ_CONTACT`: your email, sent to MusicBrainz.
- `CURATOR_TMDB_API_KEY`: free at themoviedb.org/settings/api.
- `CURATOR_OPENSUBTITLES_API_KEY`: free at opensubtitles.com/consumers.
- `CURATOR_OPENSUBTITLES_USERNAME` / `_PASSWORD`: optional login for a
  higher daily subtitle quota. When it runs out, `scan` stops
  downloading; scan again after it renews.

## Workflow

```sh
curator scan /library               # look up metadata, queue changes
curator check                       # flag suspicious entries
curator apply /library --dry-run    # preview
curator apply /library              # write the (edited) queue
```

`scan` changes nothing in root. It writes a YAML queue to
`tmp/changes.yml` (relative to the current directory), and downloads
album art to `tmp/art/` and missing subtitles to `tmp/subtitles/`,
mirroring root. In the queue, delete a field to skip that change or an
entry to skip that file; delete a downloaded file to skip it too. Each
entry's `type` (track, episode or movie) tells `check` which checks to
run.

- `--fields "title, genre"` scans only those fields and skips downloads.
- `--only "TV/Futurama"` scans one folder inside root, queuing every
  file in it, even ones already correct.
- A `.curatorignore` file in root (`.gitignore` syntax) excludes
  matches from every step.

Other steps (run any with `-h`):

- `normalize <root>`: even out audio loudness.
- `convert <root> <from> <to>`: re-encode audio or remux video, keeping
  tags, e.g. `wma mp3` or `avi mkv`.
- `rename <root>`: rename files from their tags, e.g.
  `--tracks "%num - %title" --episodes "S%seasonE%episode - %title"
  --movies "%title (%year)"`. Add `--season-folders` to rename season
  folders too (`Season %season` by default).
