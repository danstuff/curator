from argparse import Namespace
from pathlib import Path

import pytest

from media import checks, music, transcode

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


def test_song_fields_add_discnumber_only_in_disc_folders():
  assert "discnumber" in music.song_fields(Path("A/Album/Disc 2"))
  assert "discnumber" not in music.song_fields(Path("A/Album"))


@pytest.mark.parametrize("current, disc, expected", [
    (None, 2, "2"),
    ("1", 2, "2"),
    ("2/3", 2, None),  # the total is kept
    (None, None, None),  # not a disc folder
])
def test_queue_folder_disc(current, disc, expected):
  updates = {}
  music.queue_folder_disc(updates, {"discnumber": current}, disc)
  assert updates.get("discnumber") == expected


@pytest.mark.parametrize("layout, stem, expected", [
    (music.AlbumLayout("A", 5, {1: 0, 2: 3}, disc_folder=2), "05 x",
     {5, 2}),
    (music.AlbumLayout("A", 5, {1: 0, 2: 3}, disc_folder=2), "2-02 x",
     {2}),
    (music.AlbumLayout("A", 5, {1: 0, 2: 3}, disc_prefixed=True),
     "2-02 x", {2, 5}),
    (music.AlbumLayout("A", 5), "2-02 x", {2}),
    (music.AlbumLayout("A", 5), "05 x", {5}),
    (music.AlbumLayout("A", 5), "x", set()),
])
def test_filename_tracks(layout, stem, expected):
  assert music.filename_tracks(layout, stem) == expected


def disc_queue(tmp_path, entries):
  """A queue of `entries` ({file: tracknumber}) whose root holds
  their files, so check can see the album's discs."""
  root = tmp_path / "root"
  for file in entries:
    (root / file).parent.mkdir(parents=True, exist_ok=True)
    (root / file).touch()
  text = "".join(
      f"{file}:\n  title: Song {i}\n  tracknumber: {track}\n"
      for i, (file, track) in enumerate(entries.items())
  )
  queue = tmp_path / "q.yml"
  queue.write_text(f"# root: {root}\n{text}", encoding="utf-8")
  return queue


def test_check_accepts_filenames_numbered_either_way(tmp_path, answer,
                                                     capsys):
  queue = disc_queue(tmp_path, {
      "A/B/Disc 1/01 x.mp3": 1, "A/B/Disc 1/02 x.mp3": 2,
      # Filenames numbered across the album, tags per disc.
      "A/B/Disc 2/03 x.mp3": 1, "A/B/Disc 2/04 x.mp3": 2,
      # Filenames numbered per disc, tags across the album.
      "A/C/1-01 x.mp3": 1, "A/C/2-01 x.mp3": 2,
  })
  answer("2")
  checks.run_check(Namespace(queue=queue))
  assert "No inconsistencies found" in capsys.readouterr().out


def test_check_still_flags_filename_numbers_matching_neither(
    tmp_path, answer, capsys):
  queue = disc_queue(tmp_path, {
      "A/B/Disc 1/01 x.mp3": 1,
      "A/B/Disc 2/05 x.mp3": 1, "A/B/Disc 2/02 x.mp3": 2,
  })
  answer("2")
  checks.run_check(Namespace(queue=queue))
  assert "05 x.mp3: filename doesn't match" in capsys.readouterr().out


def test_check_disc_numbers(tmp_path, answer, capsys):
  queue = write_queue(tmp_path / "q.yml", (
      "A/B/Disc 1/01 x.mp3: {title: X, tracknumber: 1, discnumber: 1}\n"
      "A/B/Disc 1/02 y.mp3: {title: Y, tracknumber: 2, discnumber: 0}\n"
  ))
  answer("2")
  checks.run_check(Namespace(queue=queue))
  out = capsys.readouterr().out
  assert "entries disagree on discnumber" in out
  assert "disc number is 0" in out


LOUDNORM_STDERR = """size=N/A time=00:00:03.00 bitrate=N/A
[Parsed_loudnorm_0 @ 0x1]
{
\t"input_i" : "-21.75",
\t"input_tp" : "-18.06",
\t"input_lra" : "0.00",
\t"input_thresh" : "-31.75",
\t"target_offset" : "-0.05"
}
"""


def test_loudnorm_second_pass_uses_first_pass_measurements():
  measured = transcode.parse_loudnorm_json(LOUDNORM_STDERR)
  assert transcode.loudnorm_filter(-16.0, measured) == (
      "loudnorm=I=-16.0:TP=-1.5:LRA=11:measured_I=-21.75:"
      "measured_TP=-18.06:measured_LRA=0.00:measured_thresh=-31.75:"
      "offset=-0.05:linear=true"
  )


def test_loudnorm_rejects_unmeasurable_songs():
  with pytest.raises(RuntimeError, match="no measurements"):
    transcode.parse_loudnorm_json("ffmpeg said nothing useful")
  measured = transcode.parse_loudnorm_json(
      LOUDNORM_STDERR.replace('"-21.75"', '"-inf"'))
  with pytest.raises(RuntimeError, match="too short or quiet"):
    transcode.loudnorm_filter(-16.0, measured)
