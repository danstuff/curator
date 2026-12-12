from argparse import Namespace

import pytest

from media import checks, music

from conftest import write_queue


def test_song_filename_parsing():
  assert music.track_number_from_filename("03 - Song") == 3
  assert music.track_number_from_filename("Track 7") == 7
  assert music.track_number_from_filename("1999") is None
  assert music.strip_filename_track_prefix("03 - Song") == "Song"


def test_render_filename(tmp_path):
  song = tmp_path / "Earth, Wind & Fire" / "Album" / "x.mp3"
  tags = {"tracknumber": "3/12", "title": "Song",
          "artist": "Earth, Wind & Fire, B, C"}
  name = music.render_filename(
      "%num - %artist - %title (feat. %features)", song, tags,
  )
  assert name == "03 - Earth, Wind & Fire - Song (feat. B, C).mp3"
  tags["title"] = "Mr. Jones feat. St. Vincent..."
  assert music.render_filename("%title", song, tags) == \
      "Mr Jones feat St Vincent.mp3"


@pytest.mark.parametrize("artist, expected", [
    ("Earth, Wind & Fire", ("Earth, Wind & Fire", "")),
    ("Earth, Wind & Fire, B, C", ("Earth, Wind & Fire", "B, C")),
    ("Other, B, C", ("Other", "B, C")),  # tag doesn't match the folder
    ("Other", ("Other", "")),
    (None, ("", "")),
])
def test_split_artist(artist, expected):
  assert music.split_artist(artist, "Earth, Wind & Fire") == expected


def test_full_artist():
  assert music.full_artist("A", ["A"]) == "A"
  assert music.full_artist("A", ["A", "B", "C"]) == "A, B, C"
  # The folder name wins over MusicBrainz's spelling of the main
  # artist, and isn't repeated if credited again.
  assert music.full_artist("Beyonce", ["Beyoncé", "B", "beyonce"]) == \
      "Beyonce, B"


def test_check_song_warnings(tmp_path, answer, capsys):
  queue = write_queue(tmp_path / "q.yml", (
      "A/B/01 - One.mp3:\n  album: B\n  artist: A, Guest\n"
      "  title: One\n  tracknumber: 1\n"
      "A/B/03 - Three.mp3:\n  album: C\n  artist: Z, A\n"
      "  title: One\n  tracknumber: 3\n"
  ))
  answer("2")
  checks.run_check(Namespace(queue=queue))
  out = capsys.readouterr().out
  assert "track number(s) 2 missing" in out
  assert "same title 'One'" in out
  assert "disagree on album" in out
  assert "doesn't start with the artist folder's name 'A'" in out
  assert "disagree on artist" not in out
