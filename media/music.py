"""Music files: tag I/O, filenames, multi-disc albums, and the scan of
one album folder (artist/album/song.ext)."""

import re
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

import mutagen
from mutagen.id3 import TALB, TCON, TIT2, TPE1, TPOS, TRCK

from common.ffmpeg import replace_with, run_ffmpeg, temp_output_path
from common.files import iter_dirs, iter_files
from common.queue import build_queue_fields, restrict_updates, scan_fields
from common.text import (
    best_fuzzy_match, leading_int, render_filename as render_template,
    should_replace,
)
from common.ui import warn

from .kinds import SONG, is_audio, with_type
from .musicbrainz import album_songs, locate_song

QUEUE_FIELDS = ("album", "artist", "discnumber", "genre", "title",
                "tracknumber")
# Only songs in "Disc N" folders get one.
DISC_FIELD = "discnumber"
# Queue fields scan takes from folder names alone, without MusicBrainz.
FOLDER_FIELDS = {"album", DISC_FIELD}


# ---------------------------------------------------------------------------
# Tag I/O. mutagen's "easy" interface covers most formats; WAV needs raw
# ID3 frames.
# ---------------------------------------------------------------------------

WAV_FRAMES = {"album": TALB, "artist": TPE1, "discnumber": TPOS,
              "genre": TCON, "title": TIT2, "tracknumber": TRCK}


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
# Multi-disc albums. "Album/Disc 1", "Album/Disc 2", ... subfolders are
# one album, "Album", whose songs keep their per-disc numbers. A flat
# album folder is numbered across the album, though its filenames may
# number songs per disc: "1-01 Song", or plain numbers that restart.
# ---------------------------------------------------------------------------

DISC_FOLDER = "Disc {}"
DISC_FOLDER_RE = re.compile(r"^disc\s*(\d+)$", re.IGNORECASE)
# "1-01 Song", "CD2.03 Song": a disc number, then a two-digit track.
FILENAME_DISC_TRACK_RE = re.compile(
    r"^\s*(?:(?:cd|dis[ck])\s*)?0*(\d{1,2})[-.](\d{2})\b[\s_.-]*",
    re.IGNORECASE,
)


def disc_number(folder):
  """2 for a "Disc 2" folder, else None."""
  match = DISC_FOLDER_RE.match(Path(folder).name.strip())
  return int(match.group(1)) if match else None


def disc_track_from_filename(stem):
  """(disc, track) for a "1-01 Song"-style stem, else None."""
  match = FILENAME_DISC_TRACK_RE.match(stem)
  return (int(match.group(1)), int(match.group(2))) if match else None


def song_fields(album_dir):
  """The QUEUE_FIELDS of songs in album_dir: discnumber only in a
  "Disc N" folder, so albums not split into discs stay that way."""
  if disc_number(album_dir) is not None:
    return QUEUE_FIELDS
  return tuple(key for key in QUEUE_FIELDS if key != DISC_FIELD)


def album_folder(album_dir):
  """The whole album's folder for a disc folder, else album_dir."""
  album_dir = Path(album_dir)
  return album_dir.parent if disc_number(album_dir) else album_dir


def album_artist(album_dir):
  """The name of the artist folder above album_dir's album."""
  return album_folder(album_dir).parent.name


def sibling_discs(album_dir):
  """{disc number: dir} for every disc of album_dir's album, or {}
  unless album_dir is a disc folder."""
  if disc_number(album_dir) is None:
    return {}
  return {
      disc_number(sibling): sibling
      for sibling in iter_dirs(album_dir.parent) if disc_number(sibling)
  }


def count_audio_files(album_dir):
  return sum(1 for f in iter_files(album_dir) if is_audio(f))


def audio_stems(album_dir):
  return [f.stem for f in iter_files(album_dir) if is_audio(f)]


def cumulative_offsets(counts):
  """{disc: songs on earlier discs} from {disc: song count}."""
  offsets, total = {}, 0
  for disc in sorted(counts):
    offsets[disc] = total
    total += counts[disc]
  return offsets


@dataclass(frozen=True)
class AlbumLayout:
  """How one album folder lays out and numbers its songs."""
  name: str
  # Audio files in the whole album, every disc included.
  song_count: int
  # {disc: audio files on the album's earlier discs}; {} for one disc.
  disc_offsets: dict = field(default_factory=dict)
  # A "Disc N" folder's N: its songs keep per-disc numbers.
  disc_folder: int | None = None
  # A disc folder whose filenames number songs across the album.
  album_numbered: bool = False
  # A flat folder whose filenames all start "1-01"-style.
  disc_prefixed: bool = False
  # A flat folder whose filename numbers repeat, restarting per disc.
  repeated_numbers: bool = False


def disc_folder_layout(album_dir, discs):
  """The layout of a "Disc N" folder of the album with `discs`."""
  counts = {number: count_audio_files(d) for number, d in discs.items()}
  offsets = cumulative_offsets(counts)
  disc = disc_number(album_dir)
  tracks = [
      track for track in map(track_number_from_filename,
                             audio_stems(album_dir))
      if track is not None
  ]
  return AlbumLayout(
      album_dir.parent.name, sum(counts.values()), offsets, disc,
      album_numbered=bool(tracks) and min(tracks) > offsets[disc] > 0,
  )


def flat_layout(album_dir):
  """The layout of an album folder without disc folders."""
  stems = audio_stems(album_dir)
  pairs = [disc_track_from_filename(stem) for stem in stems]
  if stems and all(pairs):
    counts = Counter(disc for disc, _track in pairs)
    return AlbumLayout(album_dir.name, len(stems),
                       cumulative_offsets(counts), disc_prefixed=True)
  tracks = [
      track for track in map(track_number_from_filename, stems)
      if track is not None
  ]
  return AlbumLayout(album_dir.name, len(stems),
                     repeated_numbers=len(tracks) != len(set(tracks)))


def album_layout(album_dir):
  """album_dir's AlbumLayout. A disc folder is named for the whole
  album."""
  album_dir = Path(album_dir)
  discs = sibling_discs(album_dir)
  if discs:
    return disc_folder_layout(album_dir, discs)
  return flat_layout(album_dir)


@dataclass(frozen=True)
class SongPlace:
  """Where a song's filename puts it in its album."""
  title: str
  # Relative to `disc` if that's known, else to the album.
  track: int | None
  disc: int | None = None


def place_song(layout, stem):
  """The SongPlace a filename `stem` in `layout` gives."""
  if layout.disc_prefixed:
    disc, track = disc_track_from_filename(stem)
    title = FILENAME_DISC_TRACK_RE.sub("", stem, count=1).strip()
    return SongPlace(title, track, disc)
  track = track_number_from_filename(stem)
  title = strip_filename_track_prefix(stem).strip()
  if layout.disc_folder is None:
    return SongPlace(title, track)
  if layout.album_numbered and track is not None:
    track -= layout.disc_offsets[layout.disc_folder]
  return SongPlace(title, track, layout.disc_folder)


def media_starts(song_map):
  """{disc: songs on MusicBrainz's earlier media} for `song_map`."""
  return {
      song["disc"]: pos - song["disc_position"]
      for pos, song in song_map.items()
  }


def media_line_up(song_map, layout):
  """True if MusicBrainz's media are the folder's discs."""
  return set(media_starts(song_map)) == set(layout.disc_offsets)


def disc_start(song_map, layout, disc):
  """Songs before `disc`: MusicBrainz's count when its media line up
  with the album's discs (so missing files don't shift later discs),
  else the album's own files."""
  if media_line_up(song_map, layout):
    return media_starts(song_map)[disc]
  return layout.disc_offsets[disc]


def same_numbered_title(song_map, place):
  """The song closest to place's title among those numbered
  place.track on their medium, or None."""
  titles = {
      pos: song["title"] for pos, song in song_map.items()
      if song["disc_position"] == place.track
  }
  return best_fuzzy_match(titles, place.title)


def album_position(song_map, layout, place):
  """`place` as a song_map (album-relative) position, or None."""
  if place.track is None:
    return None
  if place.disc is not None:
    return disc_start(song_map, layout, place.disc) + place.track
  if layout.repeated_numbers:
    return same_numbered_title(song_map, place)
  return place.track


def track_tag(song_map, layout, pos):
  """The tracknumber for song_map's `pos`: album-relative, or in a
  disc folder relative to its disc. None if `pos` is on another of
  the album's discs."""
  if layout.disc_folder is None:
    return pos
  if media_line_up(song_map, layout) \
          and song_map[pos]["disc"] != layout.disc_folder:
    return None
  track = pos - disc_start(song_map, layout, layout.disc_folder)
  return track if track >= 1 else None


def filename_tracks(layout, stem):
  """Every tracknumber, in `layout`'s numbering, that `stem`'s number
  could mean when read as per disc or as across the album."""
  pair = disc_track_from_filename(stem)
  if pair:
    disc, track = pair
    if layout.disc_folder is None and disc in layout.disc_offsets:
      return {track, layout.disc_offsets[disc] + track}
    return {track}
  track = track_number_from_filename(stem)
  if track is None:
    return set()
  if layout.disc_folder is None:
    return {track}
  return {track, track - layout.disc_offsets[layout.disc_folder]}


def filename_track(layout, place):
  """The tracknumber a filename alone gives, or None: per disc in
  disc folders, else across the album."""
  if place.track is None or layout.disc_folder is not None:
    return place.track
  if place.disc is not None:
    return layout.disc_offsets[place.disc] + place.track
  return None if layout.repeated_numbers else place.track


# ---------------------------------------------------------------------------
# scan
# ---------------------------------------------------------------------------

def apply_song_match(updates, current, track, match):
  """Queue MusicBrainz's title and the `track` number (if known)
  where they differ."""
  if should_replace(match["title"], current.get("title")):
    updates["title"] = match["title"]
  if track is not None and normalize_track(current.get("tracknumber")) \
          != track:
    updates["tracknumber"] = str(track)


def queue_folder_album(updates, current, album_name):
  """Queue the folder-trusted album where the tag differs."""
  if (current.get("album") or "").strip() != album_name:
    updates["album"] = album_name


def queue_folder_disc(updates, current, disc):
  """Queue a "Disc N" folder's N where the tag differs ("2/3" keeps
  its total)."""
  if disc is not None and normalize_track(current.get(DISC_FIELD)) != disc:
    updates[DISC_FIELD] = str(disc)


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


def queue_filename_track(updates, current, track):
  """Last resort: the track number from the filename."""
  if "tracknumber" not in updates and track is not None \
          and normalize_track(current.get("tracknumber")) != track:
    updates["tracknumber"] = str(track)


def queue_song_match(updates, current, path, song_map, layout, place):
  """Queue MusicBrainz's title and number for the song at `path`.
  Returns its song_map position, or None (warned) if unmatched."""
  pos = locate_song(song_map, album_position(song_map, layout, place),
                    place.title)
  if pos is None:
    warn(f"No MusicBrainz match found for {path} -- queuing its "
         f"existing tags.")
    return None
  track = track_tag(song_map, layout, pos)
  if track is None:
    warn(f"{path} matches a song on another disc on MusicBrainz -- "
         f"not renumbering it.")
  apply_song_match(updates, current, track, song_map[pos])
  return pos


def coerce_queue_field(key, value):
  """Store a plain track or disc number as an int (keep "3/12"
  as-is)."""
  if key in ("tracknumber", DISC_FIELD) and str(value).strip().isdigit():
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
    cache[path.parent] = album_layout(path.parent)
  layout = cache[path.parent]
  place = place_song(layout, path.stem)

  keys = scan_fields(song_fields(path.parent), args)
  file = str(path.relative_to(root))
  updates = {}
  queue_folder_album(updates, current, layout.name)
  queue_folder_disc(updates, current, layout.disc_folder)
  if set(keys) <= FOLDER_FIELDS:
    # Nothing to look up on MusicBrainz.
    updates = restrict_updates(updates, keys)
    fields, previous = build_queue_fields(
        current, updates, keys, coerce_queue_field,
    )
    return file, with_type(SONG, fields), previous, bool(updates)
  song_map = album_songs(
      artist_name, layout.name, args, cache, layout.song_count,
  ) or {}
  pos = queue_song_match(updates, current, path, song_map, layout, place)
  credited = song_map[pos]["artists"] if pos is not None else None
  queue_artist(updates, current, artist_name, credited)
  if pos is not None:
    queue_genre(updates, current, song_map[pos].get("genre"))
  queue_filename_track(updates, current, filename_track(layout, place))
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
