"""The `scan` step: walk a library of any depth, work out what each
media folder holds, and queue its changes.

Each folder directly holding media is scanned as a unit. Mostly audio:
an album, its parent folder the artist. Mostly video: a season of a
show (its parent folder the show) or a series of movies. Folders whose
median video runs under $CURATOR_MIN_MOVIE_LENGTH minutes are tried as a
season on TVmaze first, then as movies on TMDB; longer ones the other
way round.
A lookup fails if it matches fewer than MIN_MATCHED_FRACTION of the
folder's videos."""

import statistics
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from common.cli import SECS_PER_MINUTE, env_minutes
from common.ffmpeg import ffmpeg_available
from common.files import resolve_subfolder
from common.queue import (
    TYPE_KEY, FolderDone, ScanProgress, build_queue_fields, compute_entry,
    load_progress, print_scan_summary, restrict_updates, scan_fields,
    scan_to_queue, verify_queue_root,
)
from common.text import should_replace
from common.ui import missing_package, note, warn

from .art import ART_DIR, ART_FILENAME, queue_album_art
from .kinds import EPISODE, MOVIE, SONG, is_audio, is_video, with_type
from .library import AUDIO, folder_media, iter_media_folders
from .lookups import match_episode, match_movie, show_episodes
from .music import QUEUE_FIELDS as SONG_FIELDS
from .music import album_group_key, compute_scan_change
from .lookups import TMDB_KEY_ENV
from .musicbrainz import CONTACT_ENV, configure_musicbrainz
from .subtitles import SUBTITLES_DIR, queue_subtitles, subtitle_setup
from .video import (
    INT_FIELDS, VIDEO_FIELDS, guess_episode, guess_movie, read_tags,
    runtime_secs,
)

# Folders whose median video runs this many minutes are tried as
# movies first.
MIN_MOVIE_LENGTH_ENV = "CURATOR_MIN_MOVIE_LENGTH"
DEFAULT_MIN_MOVIE_MINUTES = 60
# A lookup must match at least this share of a folder's videos.
MIN_MATCHED_FRACTION = 0.5
# Video fields scan takes from folder names alone, without a lookup.
VIDEO_FOLDER_FIELDS = {"show", "season", "series"}


@dataclass
class ScanState:
  """What one scan shares between folders."""
  root: Path
  args: Any
  read_videos: bool
  min_movie_secs: int = DEFAULT_MIN_MOVIE_MINUTES * SECS_PER_MINUTE
  cache: dict = field(default_factory=dict)
  # Album folders and (video, kind) pairs scanned, for art/subtitles.
  albums: list = field(default_factory=list)
  videos: list = field(default_factory=list)
  # What an interrupted scan already queued.
  progress: ScanProgress = field(default_factory=ScanProgress)

  def relative(self, path):
    return str(path.relative_to(self.root))


# ---------------------------------------------------------------------------
# Telling seasons from movie series
# ---------------------------------------------------------------------------

def mostly_matched(matched, total):
  return total > 0 and matched / total >= MIN_MATCHED_FRACTION


def episodes_fit(folder, videos, state):
  """True if TVmaze matches most of `videos` as episodes of the show
  named by `folder`'s parent."""
  show_dir = folder.parent
  titles = show_episodes(show_dir.name, state.args, state.cache, show_dir)
  if not titles:
    return False
  matched = sum(
      match_episode(guess_episode(v), titles) is not None for v in videos
  )
  return mostly_matched(matched, len(videos))


def movies_fit(videos, state):
  """True if TMDB matches most of `videos` as movies."""
  matched = sum(
      match_movie(guess_movie(v), state.args, state.cache) is not None
      for v in videos
  )
  return mostly_matched(matched, len(videos))


def lookup_order(runtimes, min_movie_secs):
  """(first, second) kinds to try for videos of `runtimes` seconds
  (None if unknown): movies first if the median known one is at least
  `min_movie_secs`, or none is known."""
  known = [secs for secs in runtimes if secs is not None]
  if known and statistics.median(known) < min_movie_secs:
    return EPISODE, MOVIE
  return MOVIE, EPISODE


def needs_lookups(args):
  """False if --fields asks only for fields folder names give."""
  return not args.fields or not set(args.fields) <= VIDEO_FOLDER_FIELDS


def video_kind(folder, videos, state):
  """EPISODE or MOVIE: the first kind in lookup_order whose lookup
  fits most of `videos`, else (warned) the first one tried. Without
  lookups, just the first one."""
  order = lookup_order([runtime_secs(v) for v in videos],
                       state.min_movie_secs)
  if not needs_lookups(state.args):
    return order[0]
  fits = {
      EPISODE: lambda: episodes_fit(folder, videos, state),
      MOVIE: lambda: movies_fit(videos, state),
  }
  for kind in order:
    if fits[kind]():
      return kind
  warn(f"{folder}: neither TVmaze nor TMDB matched most of its videos; "
       f"treating them as {order[0]}s.")
  return order[0]


# ---------------------------------------------------------------------------
# Video queue entries
# ---------------------------------------------------------------------------

def differs(key, new, current):
  if new is None:
    return False
  if key in INT_FIELDS:
    return new != current
  return should_replace(str(new), current)


def queue_differences(updates, current, found):
  """Add each `found` field that differs from `current`."""
  for key, value in found.items():
    if differs(key, value, current.get(key)):
      updates[key] = value


def episode_updates(path, guess, current, state):
  updates = {}
  queue_differences(updates, current, {
      "show": guess["show"], "season": guess["season"],
  })
  if not needs_lookups(state.args):
    return updates
  show_dir = path.parent.parent
  titles = show_episodes(guess["show"], state.args, state.cache, show_dir)
  match = match_episode(guess, titles) if titles else None
  numbered = (titles or {}).get((guess["season"], guess["episode"]))
  if match:
    _season, episode, title = match
    found = {"episode": episode, "title": title}
  elif numbered:
    warn(f"TVmaze's S{guess['season']:02}E{guess['episode']:02} is "
         f"{numbered!r}, not {guess['title']!r}; leaving {path} "
         f"unchanged.")
    found = {"episode": guess["episode"]}
  else:
    warn(f"No TVmaze match found for {path}")
    found = {"episode": guess["episode"]}
  queue_differences(updates, current, found)
  return updates


def movie_updates(path, guess, current, state):
  updates = {}
  queue_differences(updates, current, {"series": guess["series"]})
  if not needs_lookups(state.args):
    return updates
  match = match_movie(guess, state.args, state.cache)
  if not match:
    warn(f"No TMDB match found for {path}, using its filename.")
  queue_differences(updates, current, match or guess)
  return updates


VIDEO_SCANNERS = {
    EPISODE: (guess_episode, episode_updates),
    MOVIE: (guess_movie, movie_updates),
}


def video_entry(path, kind, state):
  """(file, fields, previous, changed) for a `kind` video."""
  guess_fields, compute_updates = VIDEO_SCANNERS[kind]
  keys = scan_fields(VIDEO_FIELDS[kind], state.args)
  current = read_tags(path)
  updates = restrict_updates(
      compute_updates(path, guess_fields(path), current, state), keys,
  )
  fields, previous = build_queue_fields(current, updates, keys)
  file = str(path.relative_to(state.root))
  return file, with_type(kind, fields), previous, bool(updates)


# ---------------------------------------------------------------------------
# Folders
# ---------------------------------------------------------------------------

def resumed(folder, files, state):
  """True if an earlier scan finished `folder`, whose `files` are then
  only kept for downloads."""
  done_kind = state.progress.folder_kind(
      state.relative(folder), [state.relative(f) for f in files],
  )
  if done_kind is None:
    return False
  if done_kind == SONG:
    state.albums.append(folder)
  else:
    state.videos.extend((f, done_kind) for f in files)
  return True


def scan_album(folder, files, state):
  """[(group key, entries)] for an album folder."""
  if not scan_fields(SONG_FIELDS, state.args):
    return []
  songs = [f for f in files if is_audio(f)]
  if resumed(folder, songs, state):
    return []
  state.albums.append(folder)
  entries = [
      compute_entry(
          lambda p: compute_scan_change(state.root, p, state.args,
                                        state.cache), path,
      ) for path in songs
  ]
  return [(album_group_key(songs[0].relative_to(state.root)), entries)]


def wants_videos(args):
  return any(scan_fields(keys, args) for keys in VIDEO_FIELDS.values())


def scan_videos(folder, files, state):
  """[(group key, entries)]: one group for a season, one per movie."""
  if not (state.read_videos and wants_videos(state.args)):
    return []
  videos = [f for f in files if is_video(f)]
  if resumed(folder, videos, state):
    return []
  kind = video_kind(folder, videos, state)
  if not scan_fields(VIDEO_FIELDS[kind], state.args):
    return []
  state.videos.extend((v, kind) for v in videos)
  entries = [
      compute_entry(lambda p: video_entry(p, kind, state), path)
      for path in videos
  ]
  if kind == EPISODE:
    return [(folder, entries)]
  return [(path, [entry]) for path, entry in zip(videos, entries)]


def scan_folder(folder, files, state):
  """[(group key, entries)] for one folder of media `files`, minus any
  entries already queued."""
  media = folder_media(folder, files)
  if media is None:
    return []
  scan = scan_album if media == AUDIO else scan_videos
  groups = [
      (key, state.progress.unqueued(entries))
      for key, entries in scan(folder, files, state)
  ]
  return [(key, entries) for key, entries in groups if entries]


def folder_kind(groups):
  """The type of a folder's scanned `groups`' entries, or None."""
  for _key, entries in groups:
    for entry in filter(None, entries):
      return entry[1][TYPE_KEY]
  return None


def iter_groups(state, subfolder=None):
  """Each queue group under state.root (or `subfolder`), with a
  FolderDone once all of a folder's groups are out. Adjacent groups
  with the same key (the discs of an album) are merged."""
  key, merged, done = object(), [], []
  for folder, files in iter_media_folders(state.root, subfolder):
    groups = scan_folder(folder, files, state)
    for group_key, entries in groups:
      if group_key != key and merged:
        yield merged
        yield from done
        merged, done = [], []
      key = group_key
      merged.extend(entries)
    kind = folder_kind(groups)
    if kind:
      done.append(FolderDone(state.relative(folder), kind))
  if merged:
    yield merged
  yield from done


# ---------------------------------------------------------------------------
# The step
# ---------------------------------------------------------------------------

def note_missing_services(args):
  """Note which lookups are unavailable. Returns whether ffmpeg is
  available to read video tags."""
  if not args.musicbrainz_contact:
    note(f"no ${CONTACT_ENV} -- skipping MusicBrainz lookups.")
  elif not configure_musicbrainz(args.musicbrainz_contact):
    missing_package("musicbrainzngs", "musicbrainzngs",
                    "music lookups disabled.")
  if not args.tmdb_api_key:
    note(f"no ${TMDB_KEY_ENV} -- movie titles come from filenames.")
  if not ffmpeg_available():
    note("ffmpeg not found -- can't read video tags, skipping videos.")
    return False
  return True


def download_extras(state, subtitles):
  """Queue album art and subtitles for what was scanned."""
  args = state.args
  if state.albums and args.art and not args.fields:
    queue_album_art(state.root, ART_DIR, ART_FILENAME,
                    args.musicbrainz_contact, state.albums)
  if subtitles and state.videos:
    queue_subtitles(state.root, *subtitles, SUBTITLES_DIR, state.videos)


def resume_progress(args):
  """The ScanProgress in an existing queue, or None. Exits if it was
  scanned from another root."""
  progress = load_progress(args.queue)
  if progress is None:
    return None
  verify_queue_root(args.queue, args.root)
  note(
      f"resuming {args.queue}: skipping its {len(progress.entries)} "
      f"queued files and {len(progress.folders)} unchanged folders. "
      f"Delete it to start over."
  )
  return progress


def run_scan(args):
  """Queue changes for every media file under root, then download
  album art and subtitles. A group with any change is queued whole.
  With --only, only its files are scanned, and all are queued."""
  min_movie_secs = env_minutes(MIN_MOVIE_LENGTH_ENV,
                               DEFAULT_MIN_MOVIE_MINUTES)
  read_videos = note_missing_services(args)
  if args.fields:
    note(f"only scanning {', '.join(args.fields)}; not downloading art "
         f"or subtitles.")
  # Checked first, so a bad --subs language fails before the slow part.
  subtitles = None
  if read_videos and args.subs and not args.fields:
    subtitles = subtitle_setup(args)
  state = ScanState(Path(args.root).absolute(), args, read_videos,
                    min_movie_secs)
  progress = resume_progress(args)
  if progress:
    state.progress = progress
  subfolder = resolve_subfolder(state.root, args.subfolder)
  if subfolder:
    note(f"only scanning {subfolder.relative_to(state.root)}.")
  try:
    counts = scan_to_queue(
        args, iter_groups(state, subfolder),
        write_all=subfolder is not None, resume=progress is not None,
    )
  except KeyboardInterrupt:
    sys.exit(f"\nInterrupted. Run the same scan again to resume from "
             f"{args.queue}.")
  counts["resumed"] = len(state.progress.entries)
  download_extras(state, subtitles)
  print_scan_summary(counts, args)
