"""The `tweak` step: edit files' current tags in $EDITOR, then write
back whatever changed."""

import os
import sys
import tempfile
from collections import Counter
from pathlib import Path

import yaml

from common.files import load_ignore_spec
from common.queue import (
    TYPE_KEY, apply_one_file, build_queue_fields, compute_entry,
    entry_text,
)
from common.ui import confirm, note, open_editor, outcome, warn

from .apply import write_entry
from .kinds import (
    EPISODE, EPISODE_ONLY_FIELDS, MOVIE, MOVIE_ONLY_FIELDS, SONG, is_audio,
    is_media, with_type,
)
from .library import iter_media_files
from .music import QUEUE_FIELDS as SONG_FIELDS
from .music import coerce_queue_field, read_song_tags, song_fields
from .video import VIDEO_FIELDS, read_tags, season_episode_from_name

# Times the editor reopens on a file that won't parse.
MAX_EDITS = 5
TWEAK_HEADER = """\
# Edit the fields below, then save and quit to write them to the files.
# Only changed fields are written. Delete an entry to leave that file
# alone, or empty this file to cancel. Tags can't be cleared (null is
# skipped), and "type" is only a label.

"""


# ---------------------------------------------------------------------------
# Reading current tags
# ---------------------------------------------------------------------------

def video_type(tags, path):
  """EPISODE or MOVIE, from a video's `tags`, else its filename."""
  if any(tags.get(k) is not None for k in EPISODE_ONLY_FIELDS):
    return EPISODE
  if any(tags.get(k) is not None for k in MOVIE_ONLY_FIELDS):
    return MOVIE
  return EPISODE if season_episode_from_name(path.stem) else MOVIE


def read_current(path):
  """(type, {field: value}) for every field `path` can hold."""
  if is_audio(path):
    tags = read_song_tags(path)
    fields, _previous = build_queue_fields(
        tags, {}, song_fields(path.parent), coerce_queue_field,
    )
    return SONG, fields
  tags = read_tags(path)
  return video_type(tags, path), tags


def shown_fields(kind, current):
  """The fields of `current` shown for a `kind` entry."""
  keys = SONG_FIELDS if kind == SONG else VIDEO_FIELDS[kind]
  return with_type(kind, {k: current[k] for k in keys if k in current})


def tweak_targets(path):
  """(root, [media files]) for a media file or folder `path`."""
  path = Path(path).absolute()
  if path.is_dir():
    return path, list(iter_media_files(path))
  if path.is_file() and is_media(path):
    return path.parent, [path]
  sys.exit(f"Error: {path} isn't a media file or folder.")


def write_tweak_file(root, files):
  """(temp YAML path, {file: current fields}) for `files` under
  `root`, laid out like scan's queue."""
  currents = {}
  handle, name = tempfile.mkstemp(prefix="curator-tweak-", suffix=".yml")
  with os.fdopen(handle, "w", encoding="utf-8") as tweak_f:
    tweak_f.write(TWEAK_HEADER)
    for path in files:
      result = compute_entry(read_current, path)
      if result is None:
        continue
      kind, current = result
      file = str(path.relative_to(root))
      currents[file] = current
      tweak_f.write(entry_text(file, shown_fields(kind, current), None))
  return Path(name), currents


# ---------------------------------------------------------------------------
# Editing
# ---------------------------------------------------------------------------

def parse_edits(tweak_file):
  """(entries, None) for the edited file, or (None, problem)."""
  try:
    entries = yaml.safe_load(tweak_file.read_text(encoding="utf-8"))
  except yaml.YAMLError as exc:
    return None, f"invalid YAML: {exc}"
  entries = entries or {}
  if not isinstance(entries, dict):
    return None, "not a mapping of files to fields"
  return entries, None


def edit_until_valid(tweak_file):
  """The edited entries, or None if the user gives up on a file that
  won't parse."""
  for _attempt in range(MAX_EDITS):
    open_editor(tweak_file)
    entries, problem = parse_edits(tweak_file)
    if problem is None:
      return entries
    warn(f"{tweak_file}: {problem}")
    if not confirm("Edit it again?"):
      return None
  return None


def entry_changes(file, fields, current):
  """{field: new value} for `fields` that differ from `current`,
  warning about any that can't be written."""
  if not isinstance(fields, dict):
    warn(f"{file}: expected fields under it, skipping.")
    return {}
  changes = {}
  for key, value in fields.items():
    if key == TYPE_KEY:
      continue
    if key not in current:
      warn(f"{file}: can't set {key!r}, skipping it.")
      continue
    old = current[key]
    if value is None:
      if old is not None:
        warn(f"{file}: can't clear {key}, leaving it as {old!r}.")
      continue
    if old is None or str(value).strip() != str(old).strip():
      changes[key] = value
  return changes


def edited_changes(entries, currents):
  """{file: {field: new value}} for every edited entry."""
  changes = {}
  for file, fields in entries.items():
    file = str(file)
    if file not in currents:
      warn(f"{file} wasn't being tweaked, skipping it.")
      continue
    changed = entry_changes(file, fields, currents[file])
    if changed:
      changes[file] = changed
  return changes


# ---------------------------------------------------------------------------
# The step
# ---------------------------------------------------------------------------

def apply_changes(root, changes, dry_run):
  spec = load_ignore_spec(root)
  counts = Counter(
      apply_one_file(root, spec, file, fields, write_entry, dry_run)
      for file, fields in changes.items()
  )
  print(f"\n{counts['applied']} {outcome('apply', dry_run)}, "
        f"{counts['error']} errors.")


def run_tweak(args):
  """Open the tags of args.path (a file or folder) in $EDITOR, then
  write every changed field back."""
  root, files = tweak_targets(args.path)
  tweak_file, currents = write_tweak_file(root, files)
  if not currents:
    tweak_file.unlink()
    note("no media files with readable tags found.")
    return
  entries = edit_until_valid(tweak_file)
  if entries is None:
    print(f"Nothing changed; your edits are kept in {tweak_file}.")
    return
  tweak_file.unlink()
  changes = edited_changes(entries, currents)
  if not changes:
    print("No changes.")
    return
  apply_changes(root, changes, args.dry_run)
