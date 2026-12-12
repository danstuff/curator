"""Reading optical discs' details: drive properties, CD tables of
contents and text, MusicBrainz disc IDs and releases, DVD/Blu-ray
titles. Pure parsing, no commands run here."""

import base64
import hashlib
import re
from dataclasses import dataclass, field

# Disc types.
AUDIO_DISC = "audio"
VIDEO_DISC = "video"
DATA_DISC = "data"

# A title this long or longer means a movie, unless it's a "Play All".
TV_THRESHOLD_SECS = 3000
# Shorter titles are menus or logos.
TV_MIN_LENGTH_SECS = 60
# Episodes are within this fraction of each other's length...
SIMILAR_LENGTH = 0.2
# ...and a Play All is within this fraction of their total.
PLAY_ALL_TOLERANCE = 0.05
MIN_PLAY_ALL_PARTS = 2

# CD frames before the first track (2 seconds at 75 frames/s).
PREGAP_FRAMES = 150
# Gap before a data track after the audio (Enhanced CD).
DATA_TRACK_GAP_FRAMES = 11400
# MusicBrainz disc IDs cover tracks 1-99.
MAX_CD_TRACKS = 99
# Folder names stay short enough for any file system.
MAX_NAME_LENGTH = 80

# "  1: 00:02:00  000000 audio  false  no    2        no"
TOC_LINE_RE = re.compile(r"^\s*(\d+):\s+\S+\s+(\d+)\s+(\w+)")
CDTEXT_TRACK_RE = re.compile(r"^CD-TEXT for Track\s+(\d+):")
CDTEXT_FIELD_RE = re.compile(r"^\t(TITLE|PERFORMER): (.*)$")
CDTEXT_FIELDS = {"TITLE": "title", "PERFORMER": "artist"}
# HandBrake's "+ title 3:" and "  + duration: 01:02:03".
HB_TITLE_RE = re.compile(r"^\+ title (\d+):")
HB_DURATION_RE = re.compile(r"^  \+ duration: (\d+):(\d+):(\d+)")
# cdparanoia -Q: "  1.    16503 [03:40.03]        0 [00:00.00] ..."
CD_TRACK_RE = re.compile(r"^\s*(\d+)\.\s+(\d+)\s")
# Characters not allowed in Windows/SMB folder names, plus controls.
UNSAFE_NAME_RE = re.compile(r'[\\/:*?"<>|\x00-\x1f\x7f]+')


@dataclass
class AudioMeta:
  """A CD's names: track 0 is the album. `names` maps a track number
  to {"title": ..., "artist": ...}."""
  disc_id: str = None
  mbid: str = None
  names: dict = field(default_factory=dict)

  def name(self, track, key):
    return (self.names.get(track) or {}).get(key)


# ---------------------------------------------------------------------------
# Drive properties
# ---------------------------------------------------------------------------

def parse_props(text):
  """{KEY: VALUE} from cdrom_id or udevadm's KEY=VALUE lines."""
  props = {}
  for line in text.splitlines():
    key, sep, value = line.partition("=")
    if sep:
      props[key.strip()] = value.strip()
  return props


def has_media(props):
  return props.get("ID_CDROM_MEDIA") == "1"


def is_audio_disc(props):
  count = props.get("ID_CDROM_MEDIA_TRACK_COUNT_AUDIO", "0")
  return count.isdigit() and int(count) > 0


def disc_type(props, titles):
  """AUDIO_DISC, VIDEO_DISC (HandBrake found `titles`) or DATA_DISC."""
  if is_audio_disc(props):
    return AUDIO_DISC
  return VIDEO_DISC if titles else DATA_DISC


def safe_name(name, default):
  """`name` as a folder name valid on Linux and Windows/SMB shares."""
  name = UNSAFE_NAME_RE.sub("_", name or "")
  name = re.sub("_+", "_", name)[:MAX_NAME_LENGTH].strip(" ._")
  return name or default


# ---------------------------------------------------------------------------
# Audio CDs
# ---------------------------------------------------------------------------

def parse_cd_toc(info):
  """(first, last, leadout, [offsets]) of the audio tracks in cd-info
  output, in frames, or None."""
  first = last = leadout = None
  offsets = []
  for line in info.splitlines():
    match = TOC_LINE_RE.match(line)
    if not match or leadout is not None:
      continue
    number, kind = int(match[1]), match[3]
    offset = int(match[2]) + PREGAP_FRAMES
    if kind == "audio":
      first = first or number
      last = number
      offsets.append(offset)
    elif kind == "leadout":
      leadout = offset
    elif last:
      leadout = offset - DATA_TRACK_GAP_FRAMES
  if last is None or leadout is None:
    return None
  return first, last, leadout, offsets


def musicbrainz_disc_id(toc):
  """The MusicBrainz disc ID of `toc` (see parse_cd_toc)."""
  first, last, leadout, offsets = toc
  parts = [f"{first:02X}{last:02X}{leadout:08X}"]
  for track in range(1, MAX_CD_TRACKS + 1):
    offset = offsets[track - first] if first <= track <= last else 0
    parts.append(f"{offset:08X}")
  digest = hashlib.sha1("".join(parts).encode("ascii")).digest()
  encoded = base64.b64encode(digest).decode("ascii")
  return encoded.translate(str.maketrans("+/=", "._-"))


def parse_cdtext(info):
  """{track: {"title", "artist"}} from cd-info's CD-Text (first
  language only); track 0 is the album."""
  names, track, languages = {}, None, 0
  for line in info.splitlines():
    if line.startswith("Language "):
      languages += 1
      if languages > 1:
        break
    if line.startswith("CD-TEXT for Disc:"):
      track = 0
      continue
    match = CDTEXT_TRACK_RE.match(line)
    if match:
      track = int(match[1])
      continue
    if not line.startswith("\t"):
      track = None
      continue
    match = CDTEXT_FIELD_RE.match(line)
    if match and track is not None:
      names.setdefault(track, {})[CDTEXT_FIELDS[match[1]]] = match[2]
  return names


def release_medium(release, disc_id, track_count):
  """The medium of `release` holding the disc: by disc ID, else by
  track count, else the first."""
  media = release.get("medium-list") or []
  by_id = [
      m for m in media
      if any(d.get("id") == disc_id for d in m.get("disc-list") or [])
  ]
  by_count = [
      m for m in media if str(m.get("track-count")) == str(track_count)
  ]
  candidates = by_id + by_count + media
  return candidates[0] if candidates else {}


def release_names(release, disc_id, track_count):
  """{track: {"title", "artist"}} from a musicbrainzngs release."""
  names = {0: {"title": release.get("title"),
               "artist": release.get("artist-credit-phrase")}}
  medium = release_medium(release, disc_id, track_count)
  for track in medium.get("track-list") or []:
    recording = track.get("recording") or {}
    names[int(track["position"])] = {
        "title": track.get("title") or recording.get("title"),
        "artist": (track.get("artist-credit-phrase")
                   or recording.get("artist-credit-phrase")),
    }
  return names


def parse_cd_tracks(text):
  """[(track, sectors)] from cdparanoia -Q's table of contents."""
  return [
      (int(m[1]), int(m[2]))
      for m in map(CD_TRACK_RE.match, text.splitlines()) if m
  ]


# ---------------------------------------------------------------------------
# Video discs
# ---------------------------------------------------------------------------

def parse_hb_titles(text):
  """[(title, seconds)] from HandBrakeCLI --scan output."""
  titles, title = [], None
  for line in text.splitlines():
    match = HB_TITLE_RE.match(line)
    if match:
      title = int(match[1])
      continue
    match = HB_DURATION_RE.match(line)
    if match and title is not None:
      hours, minutes, seconds = map(int, match.groups())
      titles.append((title, hours * 3600 + minutes * 60 + seconds))
      title = None
  return titles


def is_episode_length(length):
  return TV_MIN_LENGTH_SECS <= length < TV_THRESHOLD_SECS


def play_all_title(titles):
  """The longest title if it's a "Play All" of 2+ similar-length
  others, else None."""
  top, top_length = max(titles, key=lambda t: t[1])
  for title, length in titles:
    if title == top or not is_episode_length(length):
      continue
    similar = [
        other for t, other in titles
        if t != top and other >= TV_MIN_LENGTH_SECS
        and abs(other - length) <= length * SIMILAR_LENGTH
    ]
    if len(similar) >= MIN_PLAY_ALL_PARTS and \
        abs(sum(similar) - top_length) <= top_length * PLAY_ALL_TOLERANCE:
      return top
  return None


def tv_titles(titles):
  """The [(title, seconds)] to rip if the disc holds TV episodes (no
  movie-length title, or the longest is a Play All, which is left
  out), else []."""
  if not titles:
    return []
  play_all = play_all_title(titles)
  longest = max(length for _title, length in titles)
  if longest >= TV_THRESHOLD_SECS and play_all is None:
    return []
  return [(t, length) for t, length in titles if t != play_all]
