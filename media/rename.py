"""The `rename` step: rename files (and season folders) from their
tags. Videos with show, season or episode tags are episodes; other
videos are movies."""

from pathlib import Path

from common.files import move, rename_target, resolve_subfolder
from common.text import render_filename
from common.ui import note, warn

from .kinds import EPISODE, EPISODE_ONLY_FIELDS, MOVIE, is_audio, is_video
from .library import iter_media_files, iter_media_folders
from .music import get_tags, load_track
from .music import render_filename as render_track_filename
from .subtitles import sidecar_subtitles
from .video import read_tags

DEFAULT_SEASON_FOLDER = "Season %season"


def two_digits(value):
  return f"{value:02d}" if value is not None else "00"


def video_tag_kind(tags):
  """EPISODE if a video's `tags` have any episode-only field, else
  MOVIE."""
  if any(tags.get(key) is not None for key in EPISODE_ONLY_FIELDS):
    return EPISODE
  return MOVIE


def template_values(path, tags):
  """%placeholder values for a video at `path` from its tags."""
  return {
      "%show": tags.get("show") or "",
      "%season": two_digits(tags.get("season")),
      "%episode": two_digits(tags.get("episode")),
      "%title": (tags.get("title") or "").strip() or path.stem,
      "%series": tags.get("series") or "",
      "%year": tags.get("year") or "",
  }


def rename_video(path, template, tags, dry_run=False):
  """Rename a video (and its sidecar subtitles) from its `tags`."""
  values = template_values(path, tags)
  new_path = rename_target(path, render_filename(template, path, values))
  if new_path is None:
    return
  for sidecar in list(sidecar_subtitles(path)):
    lang_suffix = sidecar.name[len(path.stem):]
    move(sidecar, path.with_name(new_path.stem + lang_suffix), dry_run)
  move(path, new_path, dry_run)


def rename_track(path, template, dry_run=False):
  handle = load_track(path)
  if handle is None:
    warn(f"Could not read tags, skipping: {path}")
    return
  new_name = render_track_filename(template, path, get_tags(handle))
  new_path = rename_target(path, new_name)
  if new_path:
    move(path, new_path, dry_run)


def rename_file(path, args):
  """Rename one media file with its kind's template, if given."""
  if is_audio(path):
    if args.tracks:
      rename_track(path, args.tracks, args.dry_run)
    return
  tags = read_tags(path)
  kind = video_tag_kind(tags)
  template = args.episodes if kind == EPISODE else args.movies
  if template:
    rename_video(path, template, tags, args.dry_run)


def rename_season_dir(season_dir, videos, template, dry_run=False):
  """Rename `season_dir` from its episodes' show/season tags, unless
  they're missing or disagree. Folders of movies are left alone."""
  tags = [read_tags(v) for v in videos]
  if all(video_tag_kind(t) == MOVIE for t in tags):
    return
  pairs = {(t.get("show"), t.get("season")) for t in tags}
  if len(pairs) != 1:
    warn(f"Episodes disagree on show/season, not renaming: {season_dir}")
    return
  (show, season), = pairs
  if season is None:
    warn(f"No season tag, not renaming: {season_dir}")
    return
  values = {"%show": show or "", "%season": two_digits(season)}
  # Path() has no suffix, so nothing is appended to the folder name.
  new_name = render_filename(template, Path(), values)
  new_path = rename_target(season_dir, new_name)
  if new_path is not None:
    move(season_dir, new_path, dry_run)


def run_rename(args):
  """Rename tracks, episodes and movies (and optionally season
  folders) from their tags via their templates."""
  if not (args.tracks or args.episodes or args.movies
          or args.season_folders):
    note("give --tracks, --episodes, --movies and/or --season-folders "
         "-- nothing to do.")
    return
  root = Path(args.root)
  subfolder = resolve_subfolder(root, args.subfolder)
  for path in list(iter_media_files(root, subfolder)):
    try:
      rename_file(path, args)
    except (OSError, RuntimeError) as exc:
      warn(f"Failed to rename {path}: {exc}")
  if not args.season_folders:
    return
  folders = list(iter_media_folders(root, subfolder, is_video))
  for season_dir, videos in folders:
    rename_season_dir(season_dir, videos, args.season_folders,
                      args.dry_run)
