# curator

Checks and fixes metadata for a media library of music, TV episodes,
and/or movies.

Folder names are trusted for artist/album, show/season, and movie
series. Track/episode number and title are inferred from filenames
where possible.

Some examples of possible formats:

```
Music/Eagles/Hotel California/03 Life in the Fast Lane.mp3
Music/Eagles/Hotel California (Disc 2)/01 Bonus.mp3
TV/Futurama/Season 02/S02E07 A Head in the Polls.mp4
Movies/Harry Potter/Harry Potter and the Sorcerer's Stone (2001).mkv
```

## Setup

```sh
sudo apt install ffmpeg
pip install -r requirements.txt
pip install pytest && pytest tests   # optional
```

Environment variables:

- `CURATOR_MUSICBRAINZ_CONTACT`: your email, sent to MusicBrainz.
- `CURATOR_TMDB_API_KEY`: free at themoviedb.org/settings/api.
- `CURATOR_OPENSUBTITLES_API_KEY`: free at opensubtitles.com/consumers.
- `CURATOR_OPENSUBTITLES_USERNAME` / `_PASSWORD`: optional login for a
  higher daily subtitle quota.

## Workflow

```sh
curator scan /library               # look up metadata, queue changes
curator check                       # flag suspicious entries
curator apply /library --dry-run    # preview changes
curator apply /library              # write the (edited) queue
```

`scan` writes a YAML queue to `tmp/changes.yml` (relative to the
current directory), downloads album art to `tmp/art/`, and downloads
missing subtitles to `tmp/subtitles/`, mirroring root.

In the queue, delete a field to skip that change or an entry to skip
that file; delete a downloaded file to skip it too. Each entry's `type`
(song, episode, or movie) isn't written to the files; it just tells
`check` which checks to run.

Useful `scan` options:

- `--fields "title, genre"` scans only those fields and skips downloads.
- `--only "TV/Futurama"` scans one folder inside root, queuing every
  file in it, even ones already correct.

A `.curignore` file in root (`.gitignore` syntax) excludes matches from
every step.

Other steps (run with `-h` for syntax):

- `normalize <root>`: even out the loudness of all audio files.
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
