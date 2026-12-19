"""The `check` step's checks for songs, episodes and movies."""

from datetime import date
from functools import cache, partial
from pathlib import Path

from common import check as chk
from common.queue import read_root_header
from common.text import leading_int

from .kinds import EPISODE, MOVIE, SONG, entry_type
from .music import (
    DISC_FIELD, AlbumLayout, album_artist, album_layout, featured_artists,
    filename_tracks, normalize_track, strip_filename_track_prefix,
    track_number_from_filename,
)
from .video import (
    episode_from_name, season_episode_from_name, strip_episode_number,
    strip_year, year_from_name,
)

EARLIEST_FILM_YEAR = 1870
# Release dates this many years ahead are plausible.
FUTURE_YEARS_ALLOWED = 2

# ---------------------------------------------------------------------------
# Songs
# ---------------------------------------------------------------------------

TRACK_NUMBER = ("tracknumber", "track number")
DISC_NUMBER = (DISC_FIELD, "disc number")


def parse_track_total(raw):
  """The 12 in a tracknumber like "3/12", or None."""
  if not isinstance(raw, str) or "/" not in raw:
    return None
  total = raw.split("/", 1)[1].strip()
  return int(total) if total.isdigit() else None


def check_inconsistent_totals(lines, stats, album_dir, group):
  """Warn if an album's songs disagree on the "/N" total."""
  totals = chk.group_field_values(group, "tracknumber", parse_track_total)
  if len(totals) < 2:
    return
  parts = [
      f"{total} ({', '.join(f for f, _v in files)})"
      for total, files in totals.items()
  ]
  message = (
      f"{album_dir}: songs disagree on the total track count: "
      f"{', '.join(parts)}."
  )
  chk.warn_fields(lines, stats, message, [
      (f, "tracknumber") for files in totals.values() for f, _v in files
  ])


def check_album(lines, stats, album_dir, group):
  chk.check_partial_numbers(lines, stats, album_dir, group, *TRACK_NUMBER)
  chk.check_number_gaps(lines, stats, album_dir, group, *TRACK_NUMBER)
  chk.check_duplicate_titles(lines, stats, album_dir, group)
  chk.check_duplicates(
      lines, stats, album_dir, group, *TRACK_NUMBER, normalize_track,
  )
  check_inconsistent_totals(lines, stats, album_dir, group)
  # Not artist: featured artists vary per song, and
  # check_artist_matches_folder covers the main artist.
  chk.check_inconsistent(lines, stats, album_dir, group, "album")
  chk.check_inconsistent(lines, stats, album_dir, group, "genre")
  chk.check_inconsistent(lines, stats, album_dir, group, DISC_FIELD)


def artist_folder(root, file):
  """The name of the artist folder above `file`'s album, or "" if
  unknown. `root` is the scanned root, or None."""
  return album_artist((Path(root or "") / file).parent)


def check_artist_matches_folder(lines, stats, file, fields, folder):
  """Warn if artist doesn't start with the artist `folder`'s name."""
  artist = fields.get("artist")
  if not artist or not folder:
    return
  artist = str(artist).strip()
  if artist == folder or featured_artists(artist, folder):
    return
  message = (
      f"{file}: artist {artist!r} doesn't start with the artist "
      f"folder's name {folder!r}."
  )
  chk.warn_field(lines, stats, message, file, "artist")


@cache
def folder_layout(folder):
  """album_layout(folder), read once per check."""
  return album_layout(folder)


def song_layout(root, file):
  """The AlbumLayout of `file`'s folder, or a bare one if the scanned
  `root` is unknown or gone."""
  folder = Path(root or "") / Path(file).parent
  if root and folder.is_dir():
    return folder_layout(folder)
  return AlbumLayout(folder.name, 0)


def filename_has_track(root, file, fields):
  """True if `file`'s filename gives its tracknumber, read as per
  disc or as across the album."""
  track = normalize_track(fields.get("tracknumber"))
  return track is not None and track in filename_tracks(
      song_layout(root, file), Path(file).stem,
  )


def check_song(root, lines, stats, file, fields, group):
  """Per-song checks. Titles aren't checked against the album:
  eponymous songs are common."""
  # Many albums have no MusicBrainz tags, so a null genre is normal.
  chk.check_null_and_blank_fields(lines, stats, file, {
      key: value for key, value in fields.items()
      if not (key == "genre" and value is None)
  })
  chk.check_is_int(lines, stats, file, fields, *TRACK_NUMBER)
  chk.check_in_range(lines, stats, file, fields, group, *TRACK_NUMBER)
  chk.check_nonzero(lines, stats, file, fields, *TRACK_NUMBER)
  chk.check_is_int(lines, stats, file, fields, *DISC_NUMBER)
  chk.check_nonzero(lines, stats, file, fields, *DISC_NUMBER)
  if not filename_has_track(root, file, fields):
    chk.check_filename_match(
        lines, stats, file, fields, *TRACK_NUMBER,
        track_number_from_filename, strip_filename_track_prefix,
    )
  chk.check_title_number_prefix(
      lines, stats, file, fields, "tracknumber",
      track_number_from_filename,
  )
  chk.check_title_matches_field(lines, stats, file, fields, "artist")
  check_artist_matches_folder(
      lines, stats, file, fields, artist_folder(root, file),
  )


# ---------------------------------------------------------------------------
# Episodes and movies
# ---------------------------------------------------------------------------

EPISODE_NUMBER = ("episode", "episode number")
YEAR = ("year", "year")


def check_episode_group(lines, stats, season_dir, group):
  chk.check_partial_numbers(lines, stats, season_dir, group, *EPISODE_NUMBER)
  chk.check_number_gaps(lines, stats, season_dir, group, *EPISODE_NUMBER)
  chk.check_duplicate_titles(lines, stats, season_dir, group)
  chk.check_duplicates(
      lines, stats, season_dir, group, *EPISODE_NUMBER, leading_int,
  )
  for key in ("show", "season"):
    chk.check_inconsistent(lines, stats, season_dir, group, key)


def check_movie_group(lines, stats, series_dir, group):
  chk.check_duplicate_titles(lines, stats, series_dir, group)
  chk.check_inconsistent(lines, stats, series_dir, group, "series")
def check_filename_season(lines, stats, file, fields):
  """Warn if an "S01E03"-style filename names another season."""
  pair = season_episode_from_name(Path(file).stem)
  season = fields.get("season")
  if not pair or season is None or pair[0] == season:
    return
  message = (
      f"{file}: filename says season {pair[0]}, but season is "
      f"{season}."
  )
  chk.warn_field(lines, stats, message, file, "season")


def check_year_plausible(lines, stats, file, fields):
  year = fields.get("year")
  latest = date.today().year + FUTURE_YEARS_ALLOWED
  if not isinstance(year, int) or EARLIEST_FILM_YEAR <= year <= latest:
    return
  message = f"{file}: year {year} looks wrong."
  chk.warn_field(lines, stats, message, file, "year")


def check_episode(lines, stats, file, fields, group):
  chk.check_null_and_blank_fields(lines, stats, file, fields)
  for key in ("season", "episode"):
    chk.check_is_int(lines, stats, file, fields, key, key)
  chk.check_in_range(lines, stats, file, fields, group, *EPISODE_NUMBER)
  chk.check_nonzero(lines, stats, file, fields, *EPISODE_NUMBER)
  chk.check_filename_match(
      lines, stats, file, fields, *EPISODE_NUMBER,
      episode_from_name, strip_episode_number,
  )
  chk.check_title_number_prefix(
      lines, stats, file, fields, "episode", episode_from_name,
  )
  chk.check_title_matches_field(lines, stats, file, fields, "show")
  check_filename_season(lines, stats, file, fields)


def check_movie(lines, stats, file, fields, group):
  chk.check_null_and_blank_fields(lines, stats, file, fields)
  chk.check_is_int(lines, stats, file, fields, *YEAR)
  check_year_plausible(lines, stats, file, fields)
  chk.check_filename_match(
      lines, stats, file, fields, *YEAR, year_from_name, strip_year,
  )


# ---------------------------------------------------------------------------
# Dispatch by entry type
# ---------------------------------------------------------------------------

GROUP_CHECKS = {
    SONG: check_album, EPISODE: check_episode_group,
    MOVIE: check_movie_group,
}


def check_group(lines, stats, group_dir, group):
  file, fields = group[0]
  GROUP_CHECKS[entry_type(file, fields)](lines, stats, group_dir, group)


def check_entry(root, lines, stats, file, fields, group):
  kind = entry_type(file, fields)
  if kind == SONG:
    check_song(root, lines, stats, file, fields, group)
  elif kind == EPISODE:
    check_episode(lines, stats, file, fields, group)
  else:
    check_movie(lines, stats, file, fields, group)


def run_check(args):
  """Flag likely mistakes in the queue, asking how to resolve each.
  No network or root needed."""
  root = read_root_header(args.queue)
  # Entries group by folder: "Disc N" folders number songs per disc.
  chk.run_check(args.queue, check_group, partial(check_entry, root))
