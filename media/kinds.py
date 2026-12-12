"""Media file types and queue entry types."""

from pathlib import Path

from common.queue import TYPE_KEY

# Queue entry types.
TRACK = "track"
EPISODE = "episode"
MOVIE = "movie"

AUDIO_EXTENSIONS = {
    ".mp3", ".flac", ".ogg", ".oga", ".opus", ".m4a", ".aac", ".wma", ".wav",
}
VIDEO_EXTENSIONS = {
    ".mkv", ".mp4", ".m4v", ".mov", ".avi", ".wmv", ".webm", ".mpg",
    ".mpeg", ".ts",
}

# Queue fields only one entry type has, for telling types apart.
EPISODE_ONLY_FIELDS = {"show", "season", "episode"}
MOVIE_ONLY_FIELDS = {"series", "year"}


def is_audio(path):
  return path.suffix.lower() in AUDIO_EXTENSIONS


def is_video(path):
  return path.suffix.lower() in VIDEO_EXTENSIONS


def is_media(path):
  return is_audio(path) or is_video(path)


def with_type(kind, fields):
  """Queue `fields` led by their "type" field."""
  return {TYPE_KEY: kind, **fields}


def entry_type(file, fields):
  """A queue entry's type: its "type" field, else guessed from its
  extension and fields."""
  kind = fields.get(TYPE_KEY)
  if kind in (TRACK, EPISODE, MOVIE):
    return kind
  if is_audio(Path(file)):
    return TRACK
  if EPISODE_ONLY_FIELDS & set(fields):
    return EPISODE
  return MOVIE
