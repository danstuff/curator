"""The tweak step: edit current tags in an editor, then write them."""

from pathlib import Path

import pytest
import yaml

from media import tweak
from media.kinds import EPISODE, MOVIE
from media.music import read_song_tags
from media.video import read_tags

from conftest import cli_args, make_audio, make_video, needs_ffmpeg


@pytest.mark.parametrize("tags, name, kind", [
    ({"show": "S"}, "x.mkv", EPISODE),
    ({"year": 1995}, "S01E02.mkv", MOVIE),
    ({}, "Show S01E02.mkv", EPISODE),
    ({"title": "Heat"}, "Heat.mkv", MOVIE),
])
def test_video_type(tags, name, kind):
  assert tweak.video_type(tags, Path(name)) == kind


def test_entry_changes_keeps_only_real_changes(capsys):
  current = {"title": "Old", "tracknumber": 3, "genre": None,
             "album": "A"}
  fields = {"type": "song", "title": "New", "tracknumber": 3,
            "genre": "Rock", "album": None, "bogus": 1}
  assert tweak.entry_changes("f.mp3", fields, current) == {
      "title": "New", "genre": "Rock",
  }
  err = capsys.readouterr().err
  assert "can't clear album" in err
  assert "can't set 'bogus'" in err


def test_edited_changes_skips_unknown_and_unchanged(capsys):
  currents = {"a.mp3": {"title": "A"}, "b.mp3": {"title": "B"}}
  entries = {"a.mp3": {"title": "A2"}, "b.mp3": {"title": "B"},
             "c.mp3": {"title": "C"}, "d.mp3": "junk"}
  assert tweak.edited_changes(entries, currents) == {
      "a.mp3": {"title": "A2"},
  }
  assert "c.mp3 wasn't being tweaked" in capsys.readouterr().err


@pytest.mark.parametrize("text, problem", [
    ("a: [oops\n", "invalid YAML"), ("- a\n", "not a mapping"),
])
def test_parse_edits_problems(tmp_path, text, problem):
  path = tmp_path / "t.yml"
  path.write_text(text)
  entries, found = tweak.parse_edits(path)
  assert entries is None and problem in found


def test_tweak_targets_rejects_non_media(tmp_path):
  (tmp_path / "notes.txt").write_text("x")
  with pytest.raises(SystemExit, match="isn't a media file"):
    tweak.tweak_targets(tmp_path / "notes.txt")


def edit_with(monkeypatch, change):
  """Make the editor apply `change(entries)` to the tweak file.
  Returns [(path, text shown)] for each time it opened."""
  shown = []

  def fake_editor(path, line=None):
    entries = yaml.safe_load(path.read_text())
    shown.append((path, path.read_text()))
    change(entries)
    path.write_text(yaml.safe_dump(entries))

  monkeypatch.setattr(tweak, "open_editor", fake_editor)
  return shown


@needs_ffmpeg
def test_tweak_folder_writes_edits(tmp_path, monkeypatch, capsys):
  root = tmp_path / "lib"
  song = root / "Artist" / "Album" / "01 - a.mp3"
  make_audio(song, "-metadata", "title=Old", "-metadata", "track=1")
  episode = root / "Show" / "Season 1" / "S01E02 - x.mkv"
  make_video(episode, "-metadata", "title=Pilot")

  def change(entries):
    entries["Artist/Album/01 - a.mp3"]["title"] = "New"
    entries["Show/Season 1/S01E02 - x.mkv"]["show"] = "Show"

  shown = edit_with(monkeypatch, change)
  tweak.run_tweak(cli_args("tweak", root))
  tweak_file, text = shown[0]
  assert "Artist/Album/01 - a.mp3:\n  type: song\n" in text
  assert "  type: episode\n" in text
  assert not tweak_file.exists()
  assert read_song_tags(song)["title"] == "New"
  assert read_tags(episode)["show"] == "Show"
  assert "2 applied, 0 errors." in capsys.readouterr().out


@needs_ffmpeg
def test_tweak_single_file_dry_run(tmp_path, monkeypatch, capsys):
  song = tmp_path / "01 - a.mp3"
  make_audio(song, "-metadata", "title=Old")

  def change(entries):
    entries["01 - a.mp3"]["title"] = "New"

  edit_with(monkeypatch, change)
  tweak.run_tweak(cli_args("tweak", song, "--dry-run"))
  assert read_song_tags(song)["title"] == "Old"
  assert "Would apply" in capsys.readouterr().out


@needs_ffmpeg
def test_tweak_unchanged_writes_nothing(tmp_path, monkeypatch, capsys):
  song = tmp_path / "01 - a.mp3"
  make_audio(song, "-metadata", "title=Old")
  before = song.stat().st_mtime_ns
  edit_with(monkeypatch, lambda entries: None)
  tweak.run_tweak(cli_args("tweak", song))
  assert song.stat().st_mtime_ns == before
  assert "No changes." in capsys.readouterr().out


@needs_ffmpeg
def test_tweak_keeps_unparsable_edits(tmp_path, monkeypatch, answer,
                                      capsys):
  song = tmp_path / "01 - a.mp3"
  make_audio(song, "-metadata", "title=Old")
  opened = []

  def broken_editor(path, line=None):
    opened.append(path)
    path.write_text("title: [oops\n")

  monkeypatch.setattr(tweak, "open_editor", broken_editor)
  answer("n")
  tweak.run_tweak(cli_args("tweak", song))
  assert len(opened) == 1
  assert opened[0].read_text() == "title: [oops\n"
  assert "your edits are kept in" in capsys.readouterr().out
  opened[0].unlink()


@needs_ffmpeg
def test_tweak_reopens_until_valid(tmp_path, monkeypatch, answer):
  song = tmp_path / "01 - a.mp3"
  make_audio(song, "-metadata", "title=Old")
  opened = []

  def editor(path, line=None):
    opened.append(path)
    if len(opened) == 1:
      path.write_text("title: [oops\n")
    else:
      path.write_text("'01 - a.mp3':\n  title: Fixed\n")

  monkeypatch.setattr(tweak, "open_editor", editor)
  answer("")
  tweak.run_tweak(cli_args("tweak", song))
  assert len(opened) == 2
  assert read_song_tags(song)["title"] == "Fixed"
  assert not opened[0].exists()


@needs_ffmpeg
def test_tweak_shows_discnumber_only_in_disc_folders(tmp_path):
  flat = make_audio(tmp_path / "A" / "Album" / "01 x.mp3")
  disc = make_audio(tmp_path / "A" / "Set" / "Disc 2" / "01 x.mp3")
  assert "discnumber" not in tweak.read_current(flat)[1]
  assert tweak.read_current(disc)[1]["discnumber"] is None
