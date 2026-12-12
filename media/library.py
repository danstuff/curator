"""Walking a library of any depth for folders that hold media."""

from pathlib import Path

from common.files import (
    iter_dirs, iter_files, iter_kept, load_ignore_spec, on_path,
)
from common.ui import warn

from .kinds import is_audio, is_media, is_video

# Upper bound on folders visited in one walk.
MAX_FOLDERS = 1_000_000

AUDIO = "audio"
VIDEO = "video"


def in_subfolder(folder, subfolder):
  """True if `folder` is `subfolder` or inside it (or no `subfolder`
  was given)."""
  return (subfolder is None or folder == subfolder
          or subfolder in folder.parents)


def iter_media_folders(root, subfolder=None, wanted=is_media):
  """(folder, files) for every non-ignored folder under `root` (and,
  if given, in `subfolder`) directly holding `wanted` files.
  Depth-first, so the deepest folders come first, then their parent
  and siblings in name order."""
  root = Path(root)
  spec = load_ignore_spec(root)
  # (folder, expanded): a folder is yielded after its subfolders.
  stack = [(root, False)]
  # Each folder is popped twice: to expand it, then to yield it.
  for _visit in range(2 * MAX_FOLDERS):
    if not stack:
      return
    folder, expanded = stack.pop()
    if expanded:
      files = list(iter_kept(spec, root, filter(wanted, iter_files(folder))))
      if files and in_subfolder(folder, subfolder):
        yield folder, files
      continue
    stack.append((folder, True))
    subdirs = [
        d for d in iter_kept(spec, root, iter_dirs(folder))
        if on_path(d, subfolder)
    ]
    stack.extend((d, False) for d in reversed(subdirs))
  warn(f"Stopped after {MAX_FOLDERS} folders under {root}.")


def iter_media_files(root, subfolder=None, wanted=is_media):
  """Every non-ignored `wanted` file under `root` (or `subfolder`)."""
  for _folder, files in iter_media_folders(root, subfolder, wanted):
    yield from files


def folder_media(folder, files):
  """AUDIO or VIDEO, whichever most of `files` are, or None (warned)
  on a tie. The others are skipped, with a warning."""
  counts = {
      AUDIO: sum(1 for f in files if is_audio(f)),
      VIDEO: sum(1 for f in files if is_video(f)),
  }
  if counts[AUDIO] == counts[VIDEO]:
    warn(f"{folder} holds as many audio files as videos; skipping it.")
    return None
  media, other = sorted(counts, key=counts.get, reverse=True)
  if counts[other]:
    warn(f"{folder} is mostly {media}; skipping its {counts[other]} "
         f"{other} file(s).")
  return media
