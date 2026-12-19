"""MusicBrainz lookups: an album's songs, credits and genre."""

import re

try:
  import musicbrainzngs
except ImportError:
  musicbrainzngs = None

from common.http import APP_NAME, APP_VERSION, cached
from common.text import FUZZY_MATCH_THRESHOLD, best_fuzzy_match, fuzzy_ratio
from common.ui import warn

CONTACT_ENV = "CURATOR_MUSICBRAINZ_CONTACT"

def configure_musicbrainz(contact):
  """Set musicbrainzngs's user-agent; False if it isn't installed."""
  if not musicbrainzngs:
    return False
  musicbrainzngs.set_useragent(APP_NAME, APP_VERSION, contact)
  return True


RELEASE_SEARCH_LIMIT = 25


def release_matches(release, artist_name, album_name):
  """True if a search result's title and credit roughly match the
  folder names."""
  return (
      fuzzy_ratio(release.get("title"), album_name)
      >= FUZZY_MATCH_THRESHOLD
      and fuzzy_ratio(release.get("artist-credit-phrase"), artist_name)
      >= FUZZY_MATCH_THRESHOLD
  )


def release_track_count(release):
  return sum(
      int(medium.get("track-count") or 0)
      for medium in release.get("medium-list") or []
  )


def release_rank(release, song_count):
  """Sort key putting the likeliest release for a folder of
  `song_count` files (if known) first: closest track count, then
  albums over singles, then official over bootleg or promo."""
  group = release.get("release-group") or {}
  return (
      abs(release_track_count(release) - song_count)
      if song_count else 0,
      group.get("primary-type") != "Album",
      release.get("status") != "Official",
  )


def find_release_id(artist_name, album_name, song_count=None):
  """The best release matching the folder names, or None. A strict
  (exact phrase) search goes first: loose searches OR every word, so
  "Pearl Jam" by Pearl Jam ranks "Jam Jam" by anyone first. Either
  way, results must roughly match the folder names. Exact matches
  often tie (an album and its single share a title), so they're
  ranked by release_rank."""
  for strict in (True, False):
    results = musicbrainzngs.search_releases(
        artist=artist_name, release=album_name,
        limit=RELEASE_SEARCH_LIMIT, strict=strict,
    )
    candidates = [
        release for release in results.get("release-list") or []
        if release_matches(release, artist_name, album_name)
    ]
    if candidates:
      best = min(candidates,
                 key=lambda r: release_rank(r, song_count))
      return best["id"]
  return None


def credited_artists(recording):
  credit = recording.get("artist-credit") or []
  return [
      c["artist"]["name"] for c in credit
      if isinstance(c, dict) and "artist" in c
  ]


# Popular MusicBrainz tags that aren't genres.
NON_GENRE_TAGS = {
    "seen live", "favorites", "favourites", "albums i own", "owned",
    "american", "british", "english", "uk", "usa", "canadian",
    "australian", "german", "french", "swedish", "japanese",
    "male vocalists", "female vocalists", "singer-songwriter",
}
LOWERCASE_GENRE_WORDS = {"and", "n", "of", "the"}


def format_genre(tag):
  """"hip-hop" -> "Hip-Hop", "r&b" -> "R&B", "drum and bass" ->
  "Drum and Bass"."""
  first = True

  def capitalize(match):
    nonlocal first
    word = match.group(0)
    if not first and word in LOWERCASE_GENRE_WORDS:
      return word
    first = False
    return word[:1].upper() + word[1:]

  return re.sub(r"[^\W_]+", capitalize, " ".join(tag.split()))


def top_genre(entity):
  """The most-voted genre-like tag on a MusicBrainz entity, or None."""
  tags = [
      tag for tag in entity.get("tag-list") or []
      if tag.get("name")
      and tag["name"].strip().casefold() not in NON_GENRE_TAGS
  ]
  if not tags:
    return None
  best = max(tags, key=lambda tag: int(tag.get("count") or 0))
  return format_genre(best["name"])


def release_genre(release):
  """The genre for a release (looked up with "release-groups" and
  "artist-credits"): its release group's top tag, else its main
  artist's. Lookup failures are warned about, never raised."""
  group_id = (release.get("release-group") or {}).get("id")
  credit = [c for c in release.get("artist-credit") or []
            if isinstance(c, dict) and "artist" in c]
  artist_id = credit[0]["artist"].get("id") if credit else None
  lookups = (
      (group_id, "get_release_group_by_id", "release-group"),
      (artist_id, "get_artist_by_id", "artist"),
  )
  for mbid, lookup_name, key in lookups:
    if not mbid:
      continue
    lookup = getattr(musicbrainzngs, lookup_name)
    try:
      genre = top_genre(lookup(mbid, includes=["tags"])[key])
    except Exception as exc:
      warn(f"MusicBrainz {key} tag lookup failed for {mbid}: {exc}")
      continue
    if genre:
      return genre
  return None


def recognize_via_musicbrainz_text(artist_name, album_name,
                                   song_count=None):
  """{position: {"title", "artists", "genre", "disc",
  "disc_position"}} for an album, or None. Positions restart on each
  medium (disc, vinyl side), so each is offset by the earlier media's
  track counts: with 5 tracks on side A, B2 is position 7, "disc" 2
  and "disc_position" 2. "genre" is the album's, so every song shares
  it."""
  release_id = find_release_id(artist_name, album_name, song_count)
  if not release_id:
    return None
  full = musicbrainzngs.get_release_by_id(
      release_id,
      includes=["recordings", "artist-credits", "release-groups"],
  )
  genre = release_genre(full["release"])
  song_map = {}
  offset = 0
  media = full["release"].get("medium-list", [])
  for disc, medium in enumerate(media, 1):
    tracks = medium.get("track-list", [])
    for track in tracks:
      recording = track["recording"]
      disc_position = int(track["position"])
      song_map[offset + disc_position] = {
          "title": recording["title"],
          "artists": credited_artists(recording),
          "genre": genre,
          "disc": disc,
          "disc_position": disc_position,
      }
    offset += len(tracks)
  return song_map or None


def album_songs(artist_name, album_name, args, cache, song_count=None):
  """MusicBrainz's song map for an album (cached), or None if
  MusicBrainz isn't installed or there's no contact to send it."""
  if not musicbrainzngs or not args.musicbrainz_contact:
    return None
  return cached(
      cache, (artist_name, album_name),
      lambda: recognize_via_musicbrainz_text(
          artist_name, album_name, song_count,
      ),
      f"MusicBrainz search for {artist_name}/{album_name}",
  )


def locate_song(song_map, filename_track, filename_title):
  """A file's position in `song_map`: its filename's track number
  if listed, else the closest title, else None."""
  if filename_track in song_map:
    return filename_track
  if not filename_title:
    return None
  titles = {pos: data["title"] for pos, data in song_map.items()}
  return best_fuzzy_match(titles, filename_title)
