"""MusicBrainz and Cover Art Archive code, with every
network call faked out."""

import io
from argparse import Namespace
from pathlib import Path
from urllib.error import HTTPError

import pytest

from common.queue import load_queue
from media import art, checks, music, musicbrainz, scan

from conftest import make_audio, needs_ffmpeg, scan_args
from media.art import ART_DIR, ART_FILENAME

CONTACT = "me@example.com"


def music_scan_args(root, queue, *extra, musicbrainz=False):
  """`scan` arguments for a music library; MusicBrainz is off unless
  asked for, as without $CURATOR_MUSICBRAINZ_CONTACT."""
  contact = CONTACT if musicbrainz else None
  return scan_args(root, queue, *extra, musicbrainz_contact=contact)

RELEASE = {"release": {
    "release-group": {"id": "group-1"},
    "artist-credit": [{"artist": {"id": "artist-1", "name": "Artist A"}}],
    "medium-list": [{"track-list": [
    {"position": "1", "recording": {
        "title": "First Song",
        "artist-credit": [{"artist": {"name": "Artist A"}}],
    }},
    {"position": "2", "recording": {
        "title": "Second Song",
        "artist-credit": [
            {"artist": {"name": "Artist A"}}, " feat. ",
            {"artist": {"name": "Guest"}},
        ],
    }},
]}],
}}


class FakeMusicBrainz:
  """Stands in for the musicbrainzngs module."""

  def __init__(self, releases=({"id": "mbid-1"},)):
    # Releases lacking a title or credit echo the search's.
    self.releases = list(releases)
    self.searches = []

  def set_useragent(self, *_args):
    pass

  def search_releases(self, artist, release, limit, strict=False):
    self.searches.append((artist, release))
    return {"release-list": [
        {"title": release, "artist-credit-phrase": artist, **found}
        for found in self.releases
    ]}

  def get_release_by_id(self, release_id, includes):
    assert release_id == "mbid-1"
    return RELEASE

  def get_release_group_by_id(self, group_id, includes):
    assert (group_id, includes) == ("group-1", ["tags"])
    return {"release-group": {"tag-list": [
        {"name": "seen live", "count": "9"},
        {"name": "hip hop", "count": "4"},
        {"name": "jazz", "count": "1"},
    ]}}

  def get_artist_by_id(self, artist_id, includes):
    assert (artist_id, includes) == ("artist-1", ["tags"])
    return {"artist": {"tag-list": [{"name": "funk", "count": "2"}]}}


@pytest.fixture
def fake_mb(monkeypatch):
  fake = FakeMusicBrainz()
  monkeypatch.setattr(musicbrainz, "musicbrainzngs", fake)
  return fake


def jpeg_bytes():
  Image = pytest.importorskip("PIL.Image")
  buffer = io.BytesIO()
  Image.new("RGB", (10, 10), "red").save(buffer, "JPEG")
  return buffer.getvalue()


# ---------------------------------------------------------------------------
# MusicBrainz
# ---------------------------------------------------------------------------

def test_recognize_via_musicbrainz_text(fake_mb):
  assert musicbrainz.recognize_via_musicbrainz_text("Artist A", "Album") == {
      1: {"title": "First Song", "artists": ["Artist A"],
          "genre": "Hip Hop", "disc": 1, "disc_position": 1},
      2: {"title": "Second Song", "artists": ["Artist A", "Guest"],
          "genre": "Hip Hop", "disc": 1, "disc_position": 2},
  }
  assert fake_mb.searches == [("Artist A", "Album")]


def test_recognize_numbers_later_media_after_earlier_ones(fake_mb,
                                                          monkeypatch):
  def side(*titles):
    return {"track-list": [
        {"position": str(i), "recording": {"title": title}}
        for i, title in enumerate(titles, 1)
    ]}
  release = {"release": {"medium-list": [
      side("A1", "A2", "A3"), side("B1", "B2"),
  ]}}
  monkeypatch.setattr(fake_mb, "get_release_by_id",
                      lambda _id, includes: release)
  song_map = musicbrainz.recognize_via_musicbrainz_text("Artist A", "Album")
  assert {pos: data["title"] for pos, data in song_map.items()} == {
      1: "A1", 2: "A2", 3: "A3", 4: "B1", 5: "B2",
  }
  assert (song_map[5]["disc"], song_map[5]["disc_position"]) == (2, 2)


def test_genre_falls_back_to_artist_tags(fake_mb, monkeypatch):
  monkeypatch.setattr(fake_mb, "get_release_group_by_id",
                      lambda _id, includes: {"release-group": {}})
  song_map = musicbrainz.recognize_via_musicbrainz_text("Artist A", "Album")
  assert song_map[1]["genre"] == "Funk"


def test_genre_lookup_failure_keeps_songs(fake_mb, monkeypatch,
                                           capsys):
  def fail(_id, includes):
    raise OSError("down")
  monkeypatch.setattr(fake_mb, "get_release_group_by_id", fail)
  monkeypatch.setattr(fake_mb, "get_artist_by_id", fail)
  song_map = musicbrainz.recognize_via_musicbrainz_text("Artist A", "Album")
  assert song_map[2]["title"] == "Second Song"
  assert song_map[2]["genre"] is None
  assert "tag lookup failed" in capsys.readouterr().err


@pytest.mark.parametrize("tag, expected", [
    ("rock", "Rock"),
    ("drum and bass", "Drum and Bass"),
    ("r&b", "R&B"),
    ("hip-hop", "Hip-Hop"),
    ("rock 'n' roll", "Rock 'n' Roll"),
    ("the the", "The the"),
])
def test_format_genre(tag, expected):
  assert musicbrainz.format_genre(tag) == expected


@pytest.mark.parametrize("existing, genre, expected", [
    (None, "Rock", "Rock"),
    ("  ", "Rock", "Rock"),
    ("Jazz", "Rock", None),   # existing genres are kept
    (None, None, None),
])
def test_queue_genre(existing, genre, expected):
  updates = {}
  music.queue_genre(updates, {"genre": existing}, genre)
  assert updates.get("genre") == expected


def test_recognize_no_release(fake_mb):
  fake_mb.releases = []
  assert musicbrainz.recognize_via_musicbrainz_text("X", "Y") is None


def test_find_release_skips_results_not_matching_folders(fake_mb):
  fake_mb.releases = [
      {"id": "jam-jam", "title": "Jam Jam",
       "artist-credit-phrase": "Adama Dicko"},
      {"id": "pearl-jam", "title": "Pearl Jam",
       "artist-credit-phrase": "Pearl Jam"},
  ]
  assert musicbrainz.find_release_id("Pearl Jam", "Pearl Jam") == "pearl-jam"
  fake_mb.releases = fake_mb.releases[:1]
  assert musicbrainz.find_release_id("Pearl Jam", "Pearl Jam") is None
  assert len(fake_mb.searches) == 3  # strict, then loose, when unmatched


def release(release_id, primary_type, status, *track_counts):
  return {
      "id": release_id, "status": status,
      "release-group": {"primary-type": primary_type},
      "medium-list": [{"track-count": n} for n in track_counts],
  }


def test_find_release_prefers_closest_track_count(fake_mb):
  fake_mb.releases = [
      release("single", "Single", "Official", 2),
      release("bootleg", "Album", "Bootleg", 15),
      release("album", "Album", "Official", 15),
      release("double", "Album", "Official", 9, 9),
  ]
  assert musicbrainz.find_release_id("A", "B", song_count=15) == "album"
  assert musicbrainz.find_release_id("A", "B", song_count=17) == "double"
  assert musicbrainz.find_release_id("A", "B", song_count=2) == "single"
  # Unknown count: the first official album.
  assert musicbrainz.find_release_id("A", "B") == "album"


@pytest.mark.parametrize("filename_track, filename_title, expected", [
    (2, "whatever", 2),       # a filename track number wins
    (None, "second song", 2),  # else fuzzy title matching
    (None, "nothing like it", None),
])
def test_locate_song(fake_mb, filename_track, filename_title,
                      expected):
  song_map = musicbrainz.album_songs(
      "Artist A", "Album", Namespace(musicbrainz_contact=CONTACT), {},
  )
  assert musicbrainz.locate_song(
      song_map, filename_track, filename_title) == expected


def test_album_songs_cached_and_optional(fake_mb):
  cache = {}
  args = Namespace(musicbrainz_contact=CONTACT)
  musicbrainz.album_songs("A", "B", args, cache)
  musicbrainz.album_songs("A", "B", args, cache)
  assert fake_mb.searches == [("A", "B")]
  assert musicbrainz.album_songs(
      "A", "B", Namespace(musicbrainz_contact=None), {}) is None


def test_apply_song_match():
  updates = {}
  match = {"title": "Second Song", "artists": ["Artist A", "Guest"]}
  music.apply_song_match(
      updates, {"title": "second song", "tracknumber": "1"}, 2, match,
  )
  assert updates == {"title": "Second Song", "tracknumber": "2"}


@pytest.mark.parametrize("existing, credited, expected", [
    (None, ["Artist A", "Guest"], "Artist A, Guest"),
    ("Artist A", ["Artist A", "Guest"], "Artist A, Guest"),
    ("Artist A, Old", ["Artist A"], "Artist A"),     # a match wins
    ("Artist A, Guest", ["Artist A", "Guest"], None),  # already right
    ("Artist A, Guest", None, None),  # unmatched keeps features
    ("Wrong, Guest", None, "Artist A"),
    (None, None, "Artist A"),
])
def test_queue_artist(existing, credited, expected):
  updates = {}
  music.queue_artist(updates, {"artist": existing}, "Artist A", credited)
  assert updates.get("artist") == expected


@needs_ffmpeg
def test_scan_queues_musicbrainz_changes_and_art(fake_mb, monkeypatch,
                                                 tmp_path):
  monkeypatch.setattr(art, "fetch_cover_art", lambda _id: jpeg_bytes())
  root = tmp_path / "root"
  make_audio(root / "Artist A" / "Album" / "02 - second.mp3",
             "-metadata", "title=old")
  queue = tmp_path / "q.yml"
  art_dir = tmp_path / ART_DIR
  scan.run_scan(music_scan_args(root, queue, "--art", musicbrainz=True))
  assert load_queue(queue) == {"Artist A/Album/02 - second.mp3": {
      "type": "song", "album": "Album", "artist": "Artist A, Guest",
      "genre": "Hip Hop",
      "title": "Second Song", "tracknumber": 2,
  }}
  assert (art_dir / "Artist A" / "Album" / ART_FILENAME).exists()


@needs_ffmpeg
def test_scan_only_queues_given_fields(fake_mb, monkeypatch, tmp_path):
  monkeypatch.setattr(art, "fetch_cover_art", lambda _id: jpeg_bytes())
  root = tmp_path / "root"
  make_audio(root / "Artist A" / "Album" / "02 - second.mp3",
             "-metadata", "title=old")
  make_audio(root / "Artist A" / "Album" / "01 - first song.mp3",
             "-metadata", "title=First Song", "-metadata", "genre=Rock")
  queue = tmp_path / "q.yml"
  art_dir = tmp_path / ART_DIR
  scan.run_scan(music_scan_args(
      root, queue, "--art", "--fields", "genre,title", musicbrainz=True,
  ))
  assert load_queue(queue) == {
      "Artist A/Album/01 - first song.mp3": {
          "type": "song", "genre": "Rock", "title": "First Song",
      },
      "Artist A/Album/02 - second.mp3": {
          "type": "song", "genre": "Hip Hop", "title": "Second Song",
      },
  }
  assert not art_dir.exists()  # --fields skips album art


@needs_ffmpeg
def test_scan_only_folder_fields_skips_musicbrainz(fake_mb, tmp_path):
  root = tmp_path / "root"
  make_audio(root / "Artist A" / "Album" / "01 - first song.mp3",
             "-metadata", "album=Wrong")
  queue = tmp_path / "q.yml"
  scan.run_scan(music_scan_args(root, queue, "--fields", "album",
                                musicbrainz=True))
  assert load_queue(queue) == {
      "Artist A/Album/01 - first song.mp3": {
          "type": "song", "album": "Album",
      },
  }
  assert fake_mb.searches == []


@needs_ffmpeg
def test_scan_subfolder_queues_every_file_in_it(fake_mb, tmp_path):
  root = tmp_path / "root"
  for rel in ("Artist A/Album/01 - a.mp3", "Artist A/Other/01 - b.mp3",
              "Artist B/Album/01 - c.mp3"):
    make_audio(root / rel, "-metadata",
               f"album={Path(rel).parent.name}")
  queue = tmp_path / "q.yml"

  def scan_only(*only):
    queue.unlink(missing_ok=True)  # a fresh scan each time
    scan.run_scan(music_scan_args(root, queue, "--fields", "album", *only,
                                  musicbrainz=True))
    return load_queue(queue)

  assert scan_only() == {}  # every album tag is already right
  assert scan_only("--only", "Artist A") == {
      "Artist A/Album/01 - a.mp3": {"type": "song", "album": "Album"},
      "Artist A/Other/01 - b.mp3": {"type": "song", "album": "Other"},
  }
  assert set(scan_only("--only", root / "Artist A" / "Other")) == {
      "Artist A/Other/01 - b.mp3",
  }


@needs_ffmpeg
def test_scan_queues_existing_tags_when_unmatched(tmp_path, capsys):
  root = tmp_path / "root"
  make_audio(root / "Artist A" / "Album" / "03 - song.mp3",
             "-metadata", "title=Song", "-metadata", "artist=Artist A",
             "-metadata", "album=Album", "-metadata", "track=3")
  queue = tmp_path / "q.yml"
  scan.run_scan(music_scan_args(root, queue))
  assert load_queue(queue) == {"Artist A/Album/03 - song.mp3": {
      "type": "song", "album": "Album", "artist": "Artist A", "genre": None,
      "title": "Song", "tracknumber": 3,
  }}
  assert "  genre: null\n" in queue.read_text(encoding="utf-8")
  assert "queuing its existing tags" in capsys.readouterr().err


@needs_ffmpeg
def test_scan_writes_null_genre_for_untagged_albums(fake_mb,
                                                    monkeypatch, tmp_path):
  monkeypatch.setattr(fake_mb, "get_release_group_by_id",
                      lambda _id, includes: {"release-group": {}})
  monkeypatch.setattr(fake_mb, "get_artist_by_id",
                      lambda _id, includes: {"artist": {}})
  root = tmp_path / "root"
  make_audio(root / "Artist A" / "Album" / "01 - first song.mp3")
  queue = tmp_path / "q.yml"
  scan.run_scan(music_scan_args(root, queue, musicbrainz=True))
  text = queue.read_text(encoding="utf-8")
  assert "  genre: null\n" in text
  assert load_queue(queue)["Artist A/Album/01 - first song.mp3"][
      "title"] == "First Song"


@needs_ffmpeg
def test_scan_keeps_disc_folders_numbered_per_disc(fake_mb,
                                                   tmp_path, answer,
                                                   capsys):
  root = tmp_path / "root"
  first = "Artist A/Album/Disc 1/01 - first song.mp3"
  second = "Artist A/Album/Disc 2/01 - second song.mp3"
  make_audio(root / first,
             "-metadata", "title=First Song", "-metadata", "track=1")
  make_audio(root / second, "-metadata", "track=2")
  queue = tmp_path / "q.yml"
  scan.run_scan(music_scan_args(root, queue, musicbrainz=True))
  entries = load_queue(queue)
  # One MusicBrainz medium holds both discs' songs.
  assert fake_mb.searches == [("Artist A", "Album")]
  assert entries[first]["tracknumber"] == 1
  assert entries[first]["discnumber"] == 1
  assert entries[second] == {
      "type": "song", "album": "Album", "artist": "Artist A, Guest",
      "discnumber": 2, "genre": "Hip Hop",
      "title": "Second Song", "tracknumber": 1,
  }
  capsys.readouterr()

  answer("2")
  checks.run_check(Namespace(queue=queue))
  out = capsys.readouterr().out
  assert "filename doesn't match" not in out
  assert "No inconsistencies found" in out


def touch_songs(folder, *stems):
  folder.mkdir(parents=True, exist_ok=True)
  for stem in stems:
    (folder / f"{stem}.mp3").touch()


def test_album_layout_of_disc_folders(tmp_path):
  album = tmp_path / "Artist" / "Album"
  touch_songs(album / "Disc 1", "01 - a", "02 - b", "03 - c")
  touch_songs(album / "disc 2", "01 - d")
  touch_songs(tmp_path / "Artist" / "Solo" / "Disc 1", "01 - x")
  assert music.album_layout(album / "disc 2") == music.AlbumLayout(
      "Album", 4, {1: 0, 2: 3}, disc_folder=2,
  )
  assert music.album_layout(tmp_path / "Artist" / "Solo" / "Disc 1") \
      == music.AlbumLayout("Solo", 1, {1: 0}, disc_folder=1)


def test_album_layout_of_album_numbered_disc_folder(tmp_path):
  album = tmp_path / "Artist" / "Album"
  touch_songs(album / "Disc 1", "01 - a", "02 - b")
  touch_songs(album / "Disc 2", "03 - c", "04 - d")
  layout = music.album_layout(album / "Disc 2")
  assert layout.album_numbered
  assert music.place_song(layout, "04 - d") == music.SongPlace("d", 2, 2)


def test_album_layout_of_flat_folders(tmp_path):
  prefixed = tmp_path / "A" / "Prefixed"
  touch_songs(prefixed, "1-01 a", "1-02 b", "CD2.01 c")
  layout = music.album_layout(prefixed)
  assert layout == music.AlbumLayout(
      "Prefixed", 3, {1: 0, 2: 2}, disc_prefixed=True,
  )
  assert music.place_song(layout, "CD2.01 c") == music.SongPlace("c", 1, 2)
  repeated = tmp_path / "A" / "Repeated"
  touch_songs(repeated, "01 a", "02 b", "01 c")
  assert music.album_layout(repeated).repeated_numbers
  # One "1-01" among plain numbers isn't a disc prefix.
  mixed = tmp_path / "A" / "Mixed"
  touch_songs(mixed, "01 a", "10-15 Minutes")
  assert music.album_layout(mixed) == music.AlbumLayout("Mixed", 2)


def test_album_artist():
  assert music.album_artist(Path("A/Album")) == "A"
  assert music.album_artist(Path("A/Album/Disc 2")) == "A"


def song_map(*media):
  """A song_map of media given as lists of titles."""
  songs, offset = {}, 0
  for disc, titles in enumerate(media, 1):
    for position, title in enumerate(titles, 1):
      songs[offset + position] = {
          "title": title, "disc": disc, "disc_position": position,
      }
    offset += len(titles)
  return songs


def locate(songs, layout, stem):
  """(position in songs, tracknumber to tag) for a filename `stem`."""
  place = music.place_song(layout, stem)
  pos = musicbrainz.locate_song(
      songs, music.album_position(songs, layout, place), place.title,
  )
  return pos, music.track_tag(songs, layout, pos)


def test_disc_folders_follow_lined_up_media():
  songs = song_map(["A1", "A2"], ["B1", "B2"])
  # Disc 1's folder lacks A2, so its own count would put "01" at A2.
  layout = music.AlbumLayout("Album", 3, {1: 0, 2: 1}, disc_folder=2)
  assert locate(songs, layout, "01 - whatever") == (3, 1)


def test_disc_folders_count_files_when_media_differ():
  # Four vinyl sides on MusicBrainz, two disc folders here.
  songs = song_map(["A1"], ["B1"], ["C1"], ["D1"])
  layout = music.AlbumLayout("Album", 4, {1: 0, 2: 2}, disc_folder=2)
  assert locate(songs, layout, "02 - whatever") == (4, 2)


def test_disc_folder_song_matching_another_disc_keeps_its_number():
  songs = song_map(["A1", "A2"], ["B1"])
  layout = music.AlbumLayout("Album", 3, {1: 0, 2: 2}, disc_folder=2)
  assert locate(songs, layout, "A2") == (2, None)


def test_flat_folders_number_across_the_album():
  songs = song_map(["A1", "A2"], ["B1", "B2"])
  prefixed = music.AlbumLayout("Album", 4, {1: 0, 2: 2},
                               disc_prefixed=True)
  assert locate(songs, prefixed, "2-01 whatever") == (3, 3)
  repeated = music.AlbumLayout("Album", 4, repeated_numbers=True)
  assert locate(songs, repeated, "01 b1") == (3, 3)
  assert locate(songs, repeated, "01 a1") == (1, 1)
  assert locate(song_map(["A1", "A2", "B1", "B2"]), prefixed,
                "2-01 whatever") == (3, 3)


@pytest.mark.parametrize("layout, stem, expected", [
    (music.AlbumLayout("A", 2, {1: 0, 2: 1}, disc_folder=2), "01 x", 1),
    (music.AlbumLayout("A", 2, {1: 0, 2: 1}, disc_prefixed=True),
     "2-01 x", 2),
    (music.AlbumLayout("A", 2, repeated_numbers=True), "01 x", None),
    (music.AlbumLayout("A", 2), "02 x", 2),
    (music.AlbumLayout("A", 2), "x", None),
])
def test_filename_track(layout, stem, expected):
  place = music.place_song(layout, stem)
  assert music.filename_track(layout, place) == expected


# ---------------------------------------------------------------------------
# Cover Art Archive
# ---------------------------------------------------------------------------

def test_fetch_cover_art_url(monkeypatch):
  requests = []

  def fake_urlopen(request, timeout):
    requests.append(request)
    return io.BytesIO(b"img")

  monkeypatch.setattr(art, "urlopen", fake_urlopen)
  assert art.fetch_cover_art("mbid-1") == b"img"
  assert requests[0].full_url == \
      "https://coverartarchive.org/release/mbid-1/front"


def test_download_album_art_resizes(fake_mb, monkeypatch, tmp_path):
  Image = pytest.importorskip("PIL.Image")
  monkeypatch.setattr(art, "fetch_cover_art", lambda _id: jpeg_bytes())
  art.download_album_art("A", "B", tmp_path, "art.jpg")
  with Image.open(tmp_path / "art.jpg") as image:
    assert image.size == art.ALBUM_ART_SIZE


def test_download_album_art_missing(fake_mb, monkeypatch, tmp_path,
                                    capsys):
  def not_found(_id):
    raise HTTPError("url", 404, "Not Found", {}, None)
  monkeypatch.setattr(art, "fetch_cover_art", not_found)
  art.download_album_art("A", "B", tmp_path, "art.jpg")
  assert "No cover art available for A/B" in capsys.readouterr().err
  assert not (tmp_path / "art.jpg").exists()


def test_queue_album_art_skips_albums_with_art(fake_mb, monkeypatch,
                                               tmp_path):
  monkeypatch.setattr(art, "fetch_cover_art", lambda _id: jpeg_bytes())
  root = tmp_path / "root"
  (root / "A" / "Has Art").mkdir(parents=True)
  (root / "A" / "Has Art" / "art.jpg").write_bytes(b"mine")
  (root / "A" / "No Art").mkdir(parents=True)
  art_dir = tmp_path / ART_DIR
  art.queue_album_art(root, art_dir, "art.jpg", "me@example.com", [
      root / "A" / "Has Art", root / "A" / "No Art",
  ])
  assert fake_mb.searches == [("A", "No Art")]
  assert (art_dir / "A" / "No Art" / "art.jpg").exists()
  assert not (art_dir / "A" / "Has Art").exists()


def test_apply_album_art_keeps_existing(tmp_path, capsys):
  root = tmp_path / "root"
  for album in ("Has Art", "No Art"):
    (root / "A" / album).mkdir(parents=True)
    queued = tmp_path / ART_DIR / "A" / album / "art.jpg"
    queued.parent.mkdir(parents=True)
    queued.write_bytes(b"new")
  (root / "A" / "Has Art" / "art.jpg").write_bytes(b"mine")
  assert art.apply_album_art(root, tmp_path / ART_DIR) == 1
  assert (root / "A" / "Has Art" / "art.jpg").read_bytes() == b"mine"
  assert (root / "A" / "No Art" / "art.jpg").read_bytes() == b"new"
  assert "Keeping existing album art" in capsys.readouterr().out


@pytest.mark.parametrize("name, fmt", [
    ("art.jpg", "JPEG"), ("cover.png", "PNG"), ("folder.webp", "WEBP"),
])
def test_album_art_format_follows_extension(fake_mb, monkeypatch,
                                            tmp_path, name, fmt):
  Image = pytest.importorskip("PIL.Image")
  monkeypatch.setattr(art, "fetch_cover_art", lambda _id: jpeg_bytes())
  art.download_album_art("A", "B", tmp_path, name)
  with Image.open(tmp_path / name) as image:
    assert image.format == fmt


@needs_ffmpeg
def test_scan_art_skips_albums_with_art(fake_mb, monkeypatch, tmp_path):
  monkeypatch.setattr(art, "fetch_cover_art", lambda _id: jpeg_bytes())
  root = tmp_path / "root"
  make_audio(root / "A" / "Has Art" / "01 - x.mp3")
  make_audio(root / "A" / "No Art" / "01 - y.mp3")
  (root / "A" / "Has Art" / ART_FILENAME).write_bytes(b"mine")
  scan.run_scan(music_scan_args(root, tmp_path / "q.yml", "--art",
                                musicbrainz=True))
  art_dir = tmp_path / ART_DIR
  assert sorted(p.relative_to(art_dir).as_posix()
                for p in art_dir.rglob("*.*")) == [
      f"A/No Art/{ART_FILENAME}",
  ]


@needs_ffmpeg
def test_scan_art_needs_contact(fake_mb, monkeypatch, tmp_path, capsys):
  monkeypatch.setattr(art, "fetch_cover_art", lambda _id: jpeg_bytes())
  root = tmp_path / "root"
  make_audio(root / "A" / "Album" / "01 - x.mp3")
  scan.run_scan(music_scan_args(root, tmp_path / "q.yml", "--art"))
  err = capsys.readouterr().err
  assert "no $CURATOR_MUSICBRAINZ_CONTACT -- skipping MusicBrainz" in err
  assert "can't download album art" in err
  assert fake_mb.searches == []
  assert not (tmp_path / ART_DIR).exists()
