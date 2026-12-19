"""Music steps that modify files: apply, rename, convert, normalize."""

from argparse import Namespace

import pytest

from common.ffmpeg import audio_sample_rate
from media import apply, checks, music, rename, transcode
from media.art import ART_DIR

from conftest import cli_args, make_audio, needs_ffmpeg, write_queue

pytestmark = needs_ffmpeg

# Long enough for loudnorm to measure integrated loudness.
LOUDNORM_SECS = 3
# LUFS a normalized song may miss its target by.
LOUDNESS_TOLERANCE = 0.5

TAGS = {
    "album": "Album", "artist": "Artist A, Guest", "discnumber": "2",
    "genre": "Hip Hop", "title": "Song", "tracknumber": "3",
}


def read_tags(path):
  return music.get_tags(music.load_song(path))


@pytest.mark.parametrize("ext", [".mp3", ".flac", ".wav"])
def test_tag_round_trip(tmp_path, ext):
  path = make_audio(tmp_path / f"song{ext}")
  music.set_tags(music.load_song(path), TAGS)
  assert read_tags(path) == TAGS


def test_untagged_wav_reads_empty(tmp_path):
  path = make_audio(tmp_path / "song.wav")
  assert read_tags(path) == {
      "album": None, "artist": None, "discnumber": None, "genre": None,
      "title": None, "tracknumber": None,
  }


def library(tmp_path):
  root = tmp_path / "root"
  make_audio(root / "Artist A" / "Album" / "01 - one.mp3")
  make_audio(root / "Skip" / "Album" / "01 - x.mp3")
  (root / ".curignore").write_text("Skip/\n")
  return root


def test_apply_writes_tags_and_art(tmp_path):
  root = library(tmp_path)
  queue = tmp_path / "q.yml"
  queue.write_text(
      f"# root: {root.resolve()}\n"
      "Artist A/Album/01 - one.mp3:\n"
      "  album: Album\n  artist: Artist A, Guest\n  genre: Rock\n"
      "  title: '  One  '\n"
      "  tracknumber: 1\n",
      encoding="utf-8",
  )
  art_dir = tmp_path / ART_DIR
  for album in ("Artist A/Album", "Skip/Album", "Nobody/Album"):
    (art_dir / album).mkdir(parents=True)
    (art_dir / album / "art.jpg").write_bytes(b"jpeg")
  apply.run_apply(cli_args("apply", root, queue))
  tags = read_tags(root / "Artist A" / "Album" / "01 - one.mp3")
  assert tags == {
      "album": "Album", "artist": "Artist A, Guest", "discnumber": None,
      "genre": "Rock", "title": "One", "tracknumber": "1",
  }
  assert (root / "Artist A" / "Album" / "art.jpg").read_bytes() == \
      b"jpeg"
  assert not (root / "Skip" / "Album" / "art.jpg").exists()


def test_queue_fields_to_tag_updates_skips_nulls():
  assert music.queue_fields_to_tag_updates({
      "album": None, "artist": "A, B", "title": " T ",
      "tracknumber": 4,
  }) == {"artist": "A, B", "title": "T", "tracknumber": "4"}


def test_rename(tmp_path, capsys):
  root = library(tmp_path)
  song = root / "Artist A" / "Album" / "01 - one.mp3"
  music.set_tags(music.load_song(song), TAGS)
  make_audio(root / "Artist A" / "Album" / "03 - Song.mp3")
  rename.run_rename(cli_args("rename", root, "--songs", "%num - %title"))
  assert "Rename target already exists" in capsys.readouterr().err
  assert song.exists()
  rename.run_rename(cli_args("rename", root, "--songs",
                             "%title (feat. %features)"))
  assert (root / "Artist A" / "Album" / "Song (feat. Guest).mp3").exists()
  assert (root / "Skip" / "Album" / "01 - x.mp3").exists()


def test_steps_honor_subfolder(tmp_path, capsys):
  root = tmp_path / "root"
  inside = make_audio(root / "Artist A" / "Album" / "01 - in.mp3")
  outside = make_audio(root / "Artist B" / "Album" / "01 - out.mp3")
  for song in (inside, outside):
    music.set_tags(music.load_song(song), TAGS)
  sub = "Artist A/Album"
  transcode.run_normalize(Namespace(root=str(root), lufs=-16.0, dry_run=True,
                              subfolder=sub))
  transcode.run_convert(Namespace(root=str(root), from_ext="mp3",
                            to_ext="flac", dry_run=True, subfolder=sub))
  out = capsys.readouterr().out
  assert "1 song(s) would be normalized" in out
  assert "1 file(s) would be converted" in out
  assert "out.mp3" not in out
  rename.run_rename(cli_args("rename", root, "--songs", "%title",
                             "--only", sub))
  assert (inside.parent / "Song.mp3").exists()
  assert outside.exists()


def test_convert_keeps_tags(tmp_path, capsys):
  root = tmp_path / "root"
  flac = make_audio(root / "Artist A" / "Album" / "song.flac")
  music.set_tags(music.load_song(flac), TAGS)
  transcode.run_convert(Namespace(
      root=str(root), from_ext="FLAC", to_ext="mp3", dry_run=False,
      subfolder=None,
  ))
  assert "1 file(s) converted, 0 error(s)" in capsys.readouterr().out
  assert not flac.exists()
  assert read_tags(flac.with_suffix(".mp3")) == TAGS


def test_convert_same_format_is_noop(tmp_path, capsys):
  transcode.run_convert(Namespace(
      root=str(tmp_path), from_ext="mp3", to_ext=".MP3", dry_run=False,
      subfolder=None,
  ))
  assert "nothing to do" in capsys.readouterr().err


def test_normalize_keeps_tags(tmp_path, capsys):
  root = tmp_path / "root"
  song = make_audio(root / "Artist A" / "Album" / "song.mp3",
                    duration=LOUDNORM_SECS)
  music.set_tags(music.load_song(song), TAGS)
  transcode.run_normalize(Namespace(root=str(root), lufs=-16.0, dry_run=False,
                              subfolder=None))
  assert "1 song(s) normalized, 0 error(s)" in capsys.readouterr().out
  assert read_tags(song) == TAGS


def test_normalize_reaches_target_at_original_rate(tmp_path):
  song = make_audio(tmp_path / "song.flac", duration=LOUDNORM_SECS)
  transcode.normalize_song(song, -16.0)
  measured = transcode.measure_loudness(song, -16.0)
  assert abs(float(measured["input_i"]) + 16.0) < LOUDNESS_TOLERANCE
  assert audio_sample_rate(song) == 44100


def test_normalize_fails_on_songs_too_short_to_measure(tmp_path, capsys):
  root = tmp_path / "root"
  make_audio(root / "A" / "B" / "blip.flac")
  transcode.run_normalize(Namespace(root=str(root), lufs=-16.0,
                                    dry_run=False, subfolder=None))
  captured = capsys.readouterr()
  assert "too short or quiet" in captured.err
  assert "0 song(s) normalized, 1 error(s)" in captured.out


def test_check_track_totals(tmp_path, answer, capsys):
  queue = write_queue(tmp_path / "q.yml", (
      "A/B/1.mp3: {title: One, tracknumber: 1/10}\n"
      "A/B/2.mp3: {title: Two, tracknumber: 2/12}\n"
  ))
  answer("2")
  checks.run_check(Namespace(queue=queue))
  assert "disagree on the total track count" in capsys.readouterr().out


def test_check_album_genres(tmp_path, answer, capsys):
  queue = write_queue(tmp_path / "q.yml", (
      "A/B/1.mp3: {title: One, tracknumber: 1, genre: Rock}\n"
      "A/B/2.mp3: {title: Two, tracknumber: 2, genre: Jazz}\n"
  ))
  answer("2")
  checks.run_check(Namespace(queue=queue))
  assert "entries disagree on genre" in capsys.readouterr().out


def test_check_numbers_disc_folders_separately(tmp_path, answer,
                                              capsys):
  queue = write_queue(tmp_path / "q.yml", (
      "A/B/Disc 1/01 - one.mp3:\n  title: One\n  tracknumber: 1\n"
      "A/B/Disc 2/01 - two.mp3:\n  title: Two\n  tracknumber: 1\n"
  ))
  answer("2")
  checks.run_check(Namespace(queue=queue))
  assert "No inconsistencies found" in capsys.readouterr().out


def test_dry_runs_change_nothing(tmp_path, capsys):
  root = library(tmp_path)
  song = root / "Artist A" / "Album" / "01 - one.mp3"
  music.set_tags(music.load_song(song), TAGS)
  before = song.read_bytes()
  queue = tmp_path / "q.yml"
  queue.write_text(f"# root: {root.resolve()}\n"
                   "Artist A/Album/01 - one.mp3: {title: New}\n")
  art_dir = tmp_path / ART_DIR / "Artist A" / "Album"
  art_dir.mkdir(parents=True)
  (art_dir / "art.jpg").write_bytes(b"jpeg")

  apply.run_apply(cli_args("apply", root, queue, "--dry-run"))
  transcode.run_normalize(Namespace(root=str(root), lufs=-16.0, dry_run=True,
                              subfolder=None))
  transcode.run_convert(Namespace(root=str(root), from_ext="mp3",
                            to_ext="flac", dry_run=True,
                            subfolder=None))
  rename.run_rename(cli_args("rename", root, "--songs", "%title",
                             "--dry-run"))

  out = capsys.readouterr().out
  assert f"Would apply: {song}\n  title: New\n" in out
  assert "Would copy:" in out
  assert "1 album art file(s) would be copied." in out
  assert f"Would normalize: {song}" in out
  assert "Would convert: 01 - one.mp3 -> 01 - one.flac" in out
  assert "Would rename: 01 - one.mp3 -> Song.mp3" in out
  assert song.read_bytes() == before
  assert not (root / "Artist A" / "Album" / "art.jpg").exists()
  assert sorted(p.name for p in song.parent.iterdir()) == [song.name]
