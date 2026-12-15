"""Video files: name parsing, and container tags via ffprobe/ffmpeg."""

import re
from pathlib import Path

from common.ffmpeg import (
    ffprobe_json, replace_with, run_ffmpeg, temp_output_path,
)
from common.text import leading_int
from common.ui import warn

from .kinds import EPISODE, MOVIE

# Containers without a "collection" tag.
ALBUM_EXTENSIONS = {".mp4", ".m4v", ".mov", ".avi"}

EPISODE_FIELDS = ("show", "season", "episode", "title")
MOVIE_FIELDS = ("series", "title", "year")
INT_FIELDS = {"season", "episode", "year"}
VIDEO_FIELDS = {EPISODE: EPISODE_FIELDS, MOVIE: MOVIE_FIELDS}

# Queue field -> container tag.
TAG_KEYS = {
    "show": "show", "season": "season_number", "episode": "episode_sort",
    "title": "title", "series": "collection", "year": "date",
}
ALBUM_TAG_KEYS = dict(TAG_KEYS, series="album")


# ---------------------------------------------------------------------------
# Name parsing
# ---------------------------------------------------------------------------

SEASON_DIR_RE = re.compile(
    r"^\s*(?:season|series|collection|s|c)?[\s._-]*0*(\d{1,3})\s*$",
    re.IGNORECASE,
)
SPECIALS_DIR_RE = re.compile(r"^\s*specials?\s*$", re.IGNORECASE)
# "S01E03", "s1.e3", "1x03", "C01E03" (collections)
SEASON_EPISODE_RE = re.compile(
    r"\b[sc](\d{1,2})[\s._-]*e(\d{1,3})\b|\b(\d{1,2})x(\d{2,3})\b",
    re.IGNORECASE,
)
# "03 - Title", "E03 Title", "Episode 3" -- not 4-digit years.
EPISODE_PREFIX_RE = re.compile(
    r"^\s*(?:e|ep|episode)?[\s._-]*0*(\d{1,3})\b[\s._-]*", re.IGNORECASE,
)
MOVIE_YEAR_RE = re.compile(r"[\s._-]*[(\[]((?:18|19|20)\d{2})[)\]]\s*$")
SEPARATORS = " ._-"


def season_from_dir(name):
  """Season number from a folder like "Season 02", "Collection 1"
  or "Specials"."""
  if SPECIALS_DIR_RE.match(name):
    return 0
  match = SEASON_DIR_RE.match(name)
  return int(match.group(1)) if match else None


def season_episode_from_name(stem):
  """(season, episode) from an "S01E03"/"C01E03"/"1x03" token, or
  None."""
  match = SEASON_EPISODE_RE.search(stem)
  if not match:
    return None
  season, episode = match.group(1, 2) if match.group(1) else \
      match.group(3, 4)
  return int(season), int(episode)


def episode_from_name(stem):
  """Episode number from a filename stem, or None."""
  pair = season_episode_from_name(stem)
  if pair:
    return pair[1]
  match = EPISODE_PREFIX_RE.match(stem)
  return int(match.group(1)) if match else None


def strip_episode_number(stem):
  """"Show - S01E03 - Title" / "03 - Title" -> "Title"."""
  match = SEASON_EPISODE_RE.search(stem)
  if match:
    return stem[match.end():].strip(SEPARATORS)
  return EPISODE_PREFIX_RE.sub("", stem).strip(SEPARATORS)


def year_from_name(stem):
  match = MOVIE_YEAR_RE.search(stem)
  return int(match.group(1)) if match else None


def strip_year(stem):
  """"Title (2001)" -> "Title"."""
  return MOVIE_YEAR_RE.sub("", stem).strip()




def guess_episode(path):
  """Episode fields implied by `path`'s folders and filename: its
  parent is the season, and the folder above that the show."""
  path = Path(path).absolute()
  pair = season_episode_from_name(path.stem)
  season = season_from_dir(path.parent.name)
  if season is None and pair:
    season = pair[0]
  return {
      "show": path.parent.parent.name,
      "season": season,
      "episode": episode_from_name(path.stem),
      "title": strip_episode_number(path.stem) or None,
  }


def guess_movie(path):
  """Movie fields implied by `path`'s folder and filename: its parent
  is the series."""
  path = Path(path).absolute()
  return {
      "series": path.parent.name,
      "title": strip_year(path.stem),
      "year": year_from_name(path.stem),
  }


# ---------------------------------------------------------------------------
# Tag I/O via ffprobe/ffmpeg
# ---------------------------------------------------------------------------

def tag_keys(path):
  return ALBUM_TAG_KEYS if path.suffix.lower() in ALBUM_EXTENSIONS \
      else TAG_KEYS


def read_tags(path):
  """{queue field: value} from `path`'s container tags."""
  raw = ffprobe_json(path).get("format", {}).get("tags", {})
  raw = {k.lower(): v for k, v in raw.items()}
  # ffmpeg writes AVI "album" as IPRD but reads it back as "product".
  raw.setdefault("album", raw.get("product"))
  tags = {}
  for field, key in tag_keys(path).items():
    value = raw.get(key)
    if field in INT_FIELDS:
      value = leading_int(value)
    tags[field] = value
  return tags


def runtime_secs(path):
  """`path`'s length in seconds, or None if ffprobe can't tell."""
  try:
    return float(ffprobe_json(path)["format"]["duration"])
  except (RuntimeError, KeyError, ValueError):
    return None


def metadata_args(path, fields):
  args = []
  for field, key in tag_keys(path).items():
    if fields.get(field) is not None:
      args += ["-metadata", f"{key}={fields[field]}"]
  return args


def remux(path, extra_args, new_suffix=None, extra_inputs=()):
  """Copy `path`'s streams through ffmpeg with `extra_args`,
  replacing it. Returns the final path."""
  tmp_out = temp_output_path(path, new_suffix)
  cmd = ["ffmpeg", "-y", "-loglevel", "error", "-i", str(path)]
  for extra in extra_inputs:
    cmd += ["-i", str(extra)]
  # Data streams (e.g. the chapter track of a DVD rip) can't be copied
  # into most containers; chapters are rewritten from -map_chapters.
  cmd += ["-map", "0", "-map", "-0:d?", "-map_metadata", "0",
          "-c", "copy"]
  cmd += extra_args + [str(tmp_out)]
  run_ffmpeg(cmd, tmp_out)
  return replace_with(path, tmp_out, new_suffix)


def unsaved_fields(path, fields):
  """Fields whose value didn't survive being written to `path`."""
  tags = read_tags(path)
  return [
      k for k, v in fields.items()
      if k in tags and v is not None and str(tags[k]) != str(v).strip()
  ]


def write_tags(path, fields):
  args = metadata_args(path, fields)
  if not args:
    return
  remux(path, args)
  unsaved = unsaved_fields(path, fields)
  if unsaved:
    warn(f"{path.suffix} can't store {', '.join(unsaved)} for {path} "
         f"-- try `convert` to .mkv.")
