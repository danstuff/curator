"""Music files: tag I/O, filenames, multi-disc albums, and the scan of
one album folder (artist/album/song.ext)."""

import re
from dataclasses import dataclass
from pathlib import Path

import mutagen
from mutagen.id3 import TALB, TCON, TIT2, TPE1, TRCK

from common.ffmpeg import replace_with, run_ffmpeg, temp_output_path
from common.files import iter_dirs, iter_files
from common.queue import build_queue_fields, restrict_updates, scan_fields
from common.text import (
    leading_int, render_filename as render_template, should_replace,
)
from common.ui import warn

from .kinds import SONG, is_audio, with_type
from .musicbrainz import album_songs, locate_song

QUEUE_FIELDS = ("album", "artist", "genre", "title", "tracknumber")
# Queue fields scan takes from folder names alone, without MusicBrainz.
FOLDER_FIELDS = {"album"}


# ---------------------------------------------------------------------------
# Tag I/O. mutagen's "easy" interface covers most formats; WAV needs raw
# ID3 frames.
# ---------------------------------------------------------------------------

WAV_FRAMES = {"album": TALB, "artist": TPE1, "genre": TCON, "title": TIT2,
              "tracknumber": TRCK}


def load_song(path):
  """An opaque tag handle for `path`, or None if unreadable."""
  if path.suffix.lower() == ".wav":
    return ("wav", mutagen.File(str(path)))
  audio = mutagen.File(str(path), easy=True)
  return ("easy", audio) if audio is not None else None


def frame_text(tags, frame_id):
  """First text value of an ID3 frame, or None."""
  if tags is None or frame_id not in tags:
    return None
  return tags[frame_id].text[0]


def get_tags_wav(audio):
  return {
      key: frame_text(audio.tags, frame.__name__)
      for key, frame in WAV_FRAMES.items()
  }


def get_tags_easy(audio):
  def first(key):
    # ASF (wma) values are ASFUnicodeAttribute objects, not str.
    values = audio.get(key)
    return str(values[0]) if values else None

  return {key: first(key) for key in QUEUE_FIELDS}


def get_tags(handle):
  kind, audio = handle
  return get_tags_wav(audio) if kind == "wav" else get_tags_easy(audio)


def set_tags_wav(audio, updates):
  if audio.tags is None:
    audio.add_tags()
  for key, value in updates.items():
    audio.tags.add(WAV_FRAMES[key](encoding=3, text=str(value)))


def set_tags_easy(audio, updates):
  for key, value in updates.items():
    audio[key] = str(value)


def set_tags(handle, updates):
  kind, audio = handle
  if kind == "wav":
    set_tags_wav(audio, updates)
  else:
    set_tags_easy(audio, updates)
  audio.save()


def read_song_tags(path):
  handle = load_song(path)
  if handle is None:
    raise RuntimeError("could not read tags")
  return get_tags(handle)


# ---------------------------------------------------------------------------
# Filenames
# ---------------------------------------------------------------------------

# "Track 3", "track03", "01 - Song", "3 Song" -- but not 3+ digit runs
# like "400 Lux" or "1999"; albums rarely pass 99 songs.
FILENAME_TRACK_RE = re.compile(
    r"^\s*(?:track[\s_.-]*)?0*(\d{1,2})\b", re.IGNORECASE,
)
# The same prefix plus its separator: "01 - Song" -> "Song".
FILENAME_TRACK_PREFIX_RE = re.compile(
    r"^\s*(?:track[\s_.-]*)?0*\d{1,2}\b[\s_.-]*", re.IGNORECASE,
)

normalize_track = leading_int


def track_number_from_filename(stem):
  match = FILENAME_TRACK_RE.match(stem)
  return int(match.group(1)) if match else None


def strip_filename_track_prefix(stem):
  return FILENAME_TRACK_PREFIX_RE.sub("", stem)


def featured_artists(artist, main_artist):
  """What follows `main_artist` in an "artist" tag, e.g. "B, C" for
  "A, B, C" -- matched by prefix, since names can contain commas."""
  artist = (artist or "").strip()
  prefix = f"{main_artist}, "
  return artist[len(prefix):] if artist.startswith(prefix) else ""


def split_artist(artist, folder_artist):
  """(main, features) from an "artist" tag like "A, B, C" ->
  ("A", "B, C"). The artist folder's name is the main artist when
  the tag starts with it (so "Earth, Wind & Fire" stays whole);
  otherwise the main artist is the tag's first comma-separated
  entry."""
  artist = (artist or "").strip()
  if artist == folder_artist:
    return artist, ""
  features = featured_artists(artist, folder_artist)
  if features:
    return folder_artist, features
  main, _sep, features = artist.partition(", ")
  return main, features


def render_filename(template, path, tags):
  """`template` filled from `tags`, e.g. "%num - %title" ->
  "01 - Song.mp3". Periods are dropped from the title ("Mr. Jones"
  -> "Mr Jones")."""
  track_no = normalize_track(tags.get("tracknumber"))
  title = (tags.get("title") or "").replace(".", "").strip()
  main, features = split_artist(tags.get("artist"),
                                album_artist(path.parent))
  return render_template(template, path, {
      "%num": f"{track_no:02d}" if track_no is not None else "00",
      "%title": title or path.stem,
      "%artist": main,
      "%features": features,
      "%album": tags.get("album") or "",
  })

# ---------------------------------------------------------------------------
# Multi-disc albums: "Album/Disc 1", "Album/Disc 2", ... subfolders, or
# sibling "Album (Disc 1)", "Album (Disc 2)", ... folders, are one album,
# "Album". Filenames number songs per disc; the queue numbers them across
# the whole album.
# ---------------------------------------------------------------------------

DISC_FOLDER = "Disc {}"
NESTED_DISC_RE = re.compile(r"^disc\s*(\d+)$", re.IGNORECASE)
SIBLING_DISC_RE = re.compile(r"^(.+?)\s*\(disc\s*(\d+)\)\s*$",
                             re.IGNORECASE)


@dataclass(frozen=True)
class DiscFolder:
  """One disc's folder: its whole album's folder (which needn't exist
  for sibling discs), its number, and whether it's nested."""
  album_dir: Path
  number: int
  nested: bool


def parse_disc_folder(folder):
  """DiscFolder for "Album/Disc 2" or "Album (Disc 2)", else None."""
  folder = Path(folder)
  match = NESTED_DISC_RE.match(folder.name.strip())
  if match:
    return DiscFolder(folder.parent, int(match.group(1)), True)
  match = SIBLING_DISC_RE.match(folder.name)
  if match:
    return DiscFolder(folder.parent / match.group(1), int(match.group(2)),
                      False)
  return None


def album_folder(album_dir):
  """The whole album's folder for a disc folder, else album_dir."""
  parsed = parse_disc_folder(album_dir)
  return parsed.album_dir if parsed else Path(album_dir)


def album_artist(album_dir):
  """The name of the artist folder above album_dir's album."""
  return album_folder(album_dir).parent.name


def same_album(disc, other):
  return str(disc.album_dir).casefold() == str(other.album_dir).casefold()


def sibling_discs(album_dir):
  """{disc number: dir} for album_dir and its sibling discs, or {}
  unless album_dir is a nested disc or one sibling disc of several."""
  parsed = parse_disc_folder(album_dir)
  if parsed is None:
    return {}
  discs = {}
  for sibling in iter_dirs(album_dir.parent):
    other = parse_disc_folder(sibling)
    if other and same_album(other, parsed):
      discs[other.number] = sibling
  return discs if parsed.nested or len(discs) > 1 else {}


def album_identity(album_dir):
  """(album name, track offset) for album_dir. A disc of a
  multi-disc album is named for the whole album, and its songs come
  after every audio file on the earlier discs."""
  discs = sibling_discs(album_dir)
  if not discs:
    return album_dir.name, 0
  parsed = parse_disc_folder(album_dir)
  offset = sum(
      count_audio_files(disc_dir)
      for number, disc_dir in discs.items() if number < parsed.number
  )
  return parsed.album_dir.name, offset


def count_audio_files(album_dir):
  return sum(1 for f in iter_files(album_dir) if is_audio(f))


def album_song_count(album_dir):
  """Audio files in album_dir's whole album, every disc included."""
  discs = sibling_discs(album_dir) or {1: album_dir}
  return sum(count_audio_files(d) for d in discs.values())


def album_group_key(file):
  """The album a queued `file` belongs to, merging disc folders."""
  return album_folder(Path(file).parent)


def is_later_disc(file):
  """True for files in disc folders numbered over 1."""
  parsed = parse_disc_folder(Path(file).parent)
  return bool(parsed) and parsed.number > 1


# ---------------------------------------------------------------------------
# scan
# ---------------------------------------------------------------------------

def apply_song_match(updates, current, pos, match):
  """Queue MusicBrainz's title/number where they differ."""
  if should_replace(match["title"], current.get("title")):
    updates["title"] = match["title"]
  if normalize_track(current.get("tracknumber")) != pos:
    updates["tracknumber"] = str(pos)


def queue_folder_album(updates, current, album_name):
  """Queue the folder-trusted album where the tag differs."""
  if (current.get("album") or "").strip() != album_name:
    updates["album"] = album_name


def full_artist(artist_name, credited):
  """The folder's artist plus the featured artists in MusicBrainz's
  credit (all but its first, main entry), comma-separated."""
  features = [
      a for a in credited[1:] if a.casefold() != artist_name.casefold()
  ]
  return ", ".join([artist_name, *features])


def queue_genre(updates, current, genre):
  """Queue MusicBrainz's genre for songs without one; existing
  genres are kept."""
  if genre and not (current.get("genre") or "").strip():
    updates["genre"] = genre


def queue_artist(updates, current, artist_name, credited):
  """Queue the folder's artist plus featured artists. Without a
  MusicBrainz credit, an existing tag that already starts with the
  folder's artist keeps its features."""
  existing = (current.get("artist") or "").strip()
  if credited:
    wanted = full_artist(artist_name, credited)
  elif existing == artist_name or featured_artists(existing, artist_name):
    return
  else:
    wanted = artist_name
  if existing != wanted:
    updates["artist"] = wanted


def queue_filename_track(updates, current, filename_track):
  """Last resort: the track number from the filename."""
  if "tracknumber" not in updates and filename_track is not None \
          and normalize_track(current.get("tracknumber")) != filename_track:
    updates["tracknumber"] = str(filename_track)


def coerce_queue_field(key, value):
  """Store a plain tracknumber as an int (keep "3/12" as-is)."""
  if key == "tracknumber" and str(value).strip().isdigit():
    return int(value)
  return value


def compute_scan_change(root, path, args, cache):
  """(file, fields, previous, changed) for `path`'s queue entry: its
  folder is the album, and the folder above that the artist. Files
  MusicBrainz can't match count as changed, so they're queued with
  their existing tags (missing ones null) for check to flag."""
  path = Path(path).absolute()
  current = read_song_tags(path)
  artist_name = album_artist(path.parent)
  if path.parent not in cache:
    cache[path.parent] = (
        *album_identity(path.parent), album_song_count(path.parent),
    )
  album_name, track_offset, song_count = cache[path.parent]
  filename_track = track_number_from_filename(path.stem)
  if filename_track is not None:
    filename_track += track_offset
  filename_title = strip_filename_track_prefix(path.stem).strip()

  keys = scan_fields(QUEUE_FIELDS, args)
  file = str(path.relative_to(root))
  updates = {}
  queue_folder_album(updates, current, album_name)
  if set(keys) <= FOLDER_FIELDS:
    # Nothing to look up on MusicBrainz.
    updates = restrict_updates(updates, keys)
    fields, previous = build_queue_fields(
        current, updates, keys, coerce_queue_field,
    )
    return file, with_type(SONG, fields), previous, bool(updates)
  song_map = album_songs(
      artist_name, album_name, args, cache, song_count,
  ) or {}
  pos = locate_song(song_map, filename_track, filename_title)
  if pos is None:
    warn(f"No MusicBrainz match found for {path} -- queuing its "
         f"existing tags.")
  else:
    apply_song_match(updates, current, pos, song_map[pos])
  credited = song_map[pos]["artists"] if pos is not None else None
  queue_artist(updates, current, artist_name, credited)
  if pos is not None:
    queue_genre(updates, current, song_map[pos].get("genre"))
  queue_filename_track(updates, current, filename_track)
  updates = restrict_updates(updates, keys)
  # Unmatched files are always queued, so check flags their nulls.
  changed = bool(updates) or pos is None
  fields, previous = build_queue_fields(
      current, updates, keys, coerce_queue_field,
  )
  return file, with_type(SONG, fields), previous, changed
# ---------------------------------------------------------------------------
# apply
# ---------------------------------------------------------------------------

def queue_fields_to_tag_updates(fields):
  """Queue `fields` as set_tags updates, skipping nulls."""
  updates = {}
  for key in QUEUE_FIELDS:
    value = fields.get(key)
    if value is not None:
      updates[key] = str(value).strip()
  return updates


def write_song_fields(path, fields):
  updates = queue_fields_to_tag_updates(fields)
  if not updates:
    return
  handle = load_song(path)
  if handle is None:
    raise RuntimeError("could not read tags")
  set_tags(handle, updates)
# ---------------------------------------------------------------------------
# normalize / convert: ffmpeg re-encodes, mutagen re-applies the tags
# ---------------------------------------------------------------------------

def reencode(path, filter_arg=None, new_suffix=None):
  """Re-encode `path` in place, or as `new_suffix`, keeping its tags.
  Returns the final path."""
  tags = read_song_tags(path)
  tmp_out = temp_output_path(path, new_suffix)
  cmd = ["ffmpeg", "-y", "-loglevel", "error", "-i", str(path),
         "-map_metadata", "0"]
  if filter_arg:
    cmd += ["-af", filter_arg]
  run_ffmpeg(cmd + [str(tmp_out)], tmp_out)
  final_path = replace_with(path, tmp_out, new_suffix)
  out_handle = load_song(final_path)
  if out_handle is not None:
    set_tags(out_handle, {k: v for k, v in tags.items() if v})
  return final_path
