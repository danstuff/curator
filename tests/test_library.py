"""Walking libraries of any depth, and telling media types apart."""

import pytest

from media import library
from media.kinds import EPISODE, MOVIE, TRACK, entry_type


def touch(root, *rels):
  for rel in rels:
    (root / rel).parent.mkdir(parents=True, exist_ok=True)
    (root / rel).touch()


def walk(root, subfolder=None):
  """[(folder, [file names])] relative to `root`."""
  return [
      (folder.relative_to(root).as_posix(), [f.name for f in files])
      for folder, files in library.iter_media_folders(root, subfolder)
  ]


def test_walk_is_depth_first_deepest_first(tmp_path):
  touch(tmp_path, "A/A1/x.mp3", "A/A2/y.mkv", "A/loose.mkv",
        "B/Season 1/e.mkv", "top.mp3")
  assert walk(tmp_path) == [
      ("A/A1", ["x.mp3"]), ("A/A2", ["y.mkv"]), ("A", ["loose.mkv"]),
      ("B/Season 1", ["e.mkv"]), (".", ["top.mp3"]),
  ]


def test_walk_skips_non_media_and_ignored(tmp_path):
  touch(tmp_path, "A/notes.txt", "A/cover.jpg", "Skip/x.mp3",
        "Keep/deep/er/x.flac")
  (tmp_path / ".curatorignore").write_text("Skip/\n")
  assert walk(tmp_path) == [("Keep/deep/er", ["x.flac"])]


def test_walk_subfolder(tmp_path):
  touch(tmp_path, "A/B/x.mp3", "A/y.mp3", "C/z.mp3", "top.mp3")
  assert walk(tmp_path, tmp_path / "A") == [
      ("A/B", ["x.mp3"]), ("A", ["y.mp3"]),
  ]
  assert walk(tmp_path, tmp_path / "A" / "B") == [("A/B", ["x.mp3"])]


def test_walk_stops_at_folder_limit(tmp_path, monkeypatch, capsys):
  touch(tmp_path, "A/x.mp3", "B/y.mp3", "C/z.mp3")
  monkeypatch.setattr(library, "MAX_FOLDERS", 2)
  assert len(walk(tmp_path)) == 1
  assert "Stopped after 2 folders" in capsys.readouterr().err


def test_iter_media_files_filters(tmp_path):
  touch(tmp_path, "A/x.mp3", "A/y.MKV", "B/z.flac")
  found = library.iter_media_files(tmp_path, wanted=library.is_audio)
  assert [p.name for p in found] == ["x.mp3", "z.flac"]


@pytest.mark.parametrize("names, media", [
    (["a.mp3", "b.flac", "c.mkv"], library.AUDIO),
    (["a.mkv", "b.mp4", "c.mp3"], library.VIDEO),
    (["a.mp3"], library.AUDIO),
])
def test_folder_media_majority(tmp_path, names, media):
  files = [tmp_path / n for n in names]
  assert library.folder_media(tmp_path, files) == media


def test_folder_media_warns(tmp_path, capsys):
  files = [tmp_path / n for n in ("a.mp3", "b.mp3", "v.mkv")]
  library.folder_media(tmp_path, files)
  assert "skipping its 1 video file(s)" in capsys.readouterr().err
  tie = [tmp_path / n for n in ("a.mp3", "v.mkv")]
  assert library.folder_media(tmp_path, tie) is None
  assert "as many audio files as videos" in capsys.readouterr().err


@pytest.mark.parametrize("file, fields, kind", [
    ("a/b.mkv", {"type": "movie", "show": "S"}, MOVIE),
    ("a/b.mp3", {"title": "T"}, TRACK),
    ("a/b.mkv", {"season": 1}, EPISODE),
    ("a/b.mkv", {"title": "T"}, MOVIE),
    ("a/b.mkv", {"type": "bogus", "episode": 2}, EPISODE),
])
def test_entry_type(file, fields, kind):
  assert entry_type(file, fields) == kind
