"""Telling seasons from movie series, and scanning mixed libraries."""

from pathlib import Path

import pytest

from common.queue import load_queue
from media import checks, lookups, scan
from media.kinds import EPISODE, MOVIE

from conftest import (
    cli_args, make_audio, make_video, needs_ffmpeg, scan_args,
)


def videos(count):
  return [Path(f"Show/Season 1/S01E{i:02}.mkv") for i in range(count)]


@pytest.mark.parametrize("count, order", [
    (1, (MOVIE, EPISODE)), (8, (MOVIE, EPISODE)), (9, (EPISODE, MOVIE)),
])
def test_lookup_order_threshold(count, order):
  assert scan.lookup_order(videos(count), 8) == order


def test_season_threshold_env(monkeypatch):
  assert scan.season_threshold() == 8
  monkeypatch.setenv("CURATOR_SEASON_THRESHOLD", " 2 ")
  assert scan.season_threshold() == 2
  monkeypatch.setenv("CURATOR_SEASON_THRESHOLD", "-1")
  with pytest.raises(SystemExit, match="whole number"):
    scan.season_threshold()


@pytest.mark.parametrize("matched, total, expected", [
    (1, 2, True), (2, 2, True), (1, 3, False), (0, 1, False), (0, 0, False),
])
def test_mostly_matched(matched, total, expected):
  assert scan.mostly_matched(matched, total) == expected


def fake_fits(monkeypatch, episodes, movies):
  """Make episodes_fit/movies_fit answer as given, recording order."""
  calls = []

  def fits(kind, answer):
    def fit(*_args):
      calls.append(kind)
      return answer
    return fit

  monkeypatch.setattr(scan, "episodes_fit", fits(EPISODE, episodes))
  monkeypatch.setattr(scan, "movies_fit", fits(MOVIE, movies))
  return calls


def state(*argv):
  return scan.ScanState(Path("r"), cli_args("scan", "r", *argv), True)


@pytest.mark.parametrize("count, episodes, movies, kind, calls", [
    (9, True, True, EPISODE, [EPISODE]),
    (9, False, True, MOVIE, [EPISODE, MOVIE]),
    (2, True, True, MOVIE, [MOVIE]),
    (2, True, False, EPISODE, [MOVIE, EPISODE]),
    (9, False, False, EPISODE, [EPISODE, MOVIE]),
    (2, False, False, MOVIE, [MOVIE, EPISODE]),
])
def test_video_kind_fallback(monkeypatch, capsys, count, episodes, movies,
                             kind, calls):
  made = fake_fits(monkeypatch, episodes, movies)
  assert scan.video_kind(Path("Show/Season 1"), videos(count),
                         state()) == kind
  assert made == calls
  neither = "neither TVmaze nor TMDB" in capsys.readouterr().err
  assert neither == (not (episodes or movies))


def test_video_kind_without_lookups(monkeypatch):
  made = fake_fits(monkeypatch, True, True)
  kind = scan.video_kind(Path("S/1"), videos(9),
                         state("--fields", "show,series"))
  assert (kind, made) == (EPISODE, [])


def test_episodes_fit_needs_most_matched(monkeypatch):
  titles = {(1, 0): "x", (1, 1): "x"}
  monkeypatch.setattr(scan, "show_episodes",
                      lambda show, args, cache, show_dir: titles)
  folder = Path("Show/Season 1")
  assert scan.episodes_fit(folder, videos(4), state())
  assert not scan.episodes_fit(folder, videos(5), state())
  monkeypatch.setattr(scan, "show_episodes", lambda *_args: None)
  assert not scan.episodes_fit(folder, videos(1), state())


def test_movies_fit_needs_most_matched(monkeypatch):
  found = {"Heat": {"title": "Heat", "year": 1995}}
  monkeypatch.setattr(scan, "match_movie",
                      lambda guess, args, cache: found.get(guess["title"]))
  heat, other = Path("M/Heat.mkv"), Path("M/Other.mkv")
  assert scan.movies_fit([heat, other], state())
  assert not scan.movies_fit([heat, other, Path("M/Third.mkv")], state())


@needs_ffmpeg
def test_scan_mixed_library(tmp_path, monkeypatch, answer, capsys):
  root = tmp_path / "root"
  album = root / "Music" / "Artist" / "Album"
  make_audio(album / "01 - One.mp3")
  make_audio(album / "02 - Two.mp3")
  make_video(album / "Making Of.mkv")
  season = root / "TV" / "Show" / "Season 1"
  titles = {(1, n): f"Part {chr(ord('A') + n)}" for n in range(1, 10)}
  for (_season, number), title in titles.items():
    make_video(season / f"S01E{number:02} - {title}.mkv")
  make_video(root / "Movies" / "Heat (1995).mkv")
  monkeypatch.setattr(lookups, "tvmaze_episodes", lambda show, local: (
      (show, titles) if show == "Show" else None))
  queue = tmp_path / "q.yml"
  scan.run_scan(scan_args(root, queue))
  entries = load_queue(queue)
  types = {file: fields["type"] for file, fields in entries.items()}
  assert types["Music/Artist/Album/01 - One.mp3"] == "song"
  assert "Music/Artist/Album/Making Of.mkv" not in types
  assert types["TV/Show/Season 1/S01E09 - Part J.mkv"] == "episode"
  assert types["Movies/Heat (1995).mkv"] == "movie"
  assert entries["Movies/Heat (1995).mkv"]["series"] == "Movies"
  assert entries["Music/Artist/Album/01 - One.mp3"]["artist"] == "Artist"
  assert "skipping its 1 video file(s)" in capsys.readouterr().err

  answer("2")
  checks.run_check(cli_args("check", queue))
  out = capsys.readouterr().out
  # Each type gets its own checks.
  assert "Album/01 - One.mp3: title couldn't be determined" in out
  assert "TV/Show" not in out


@needs_ffmpeg
def test_scan_library_root_is_an_album(tmp_path):
  """Folders above root still name the artist."""
  root = tmp_path / "Artist" / "Album"
  make_audio(root / "01 - One.mp3")
  queue = tmp_path / "q.yml"
  scan.run_scan(scan_args(root, queue))
  assert load_queue(queue)["01 - One.mp3"]["artist"] == "Artist"


def test_check_groups_by_type():
  assert checks.group_key("A/B (Disc 2)/x.mp3", {"type": "song"}) == \
      Path("A/B")
  assert checks.group_key("A/B (Disc 2)/x.mkv", {"type": "episode"}) == \
      Path("A/B (Disc 2)")


def test_artist_folder():
  assert checks.artist_folder("/lib/Artist", "Album/x.mp3") == "Artist"
  assert checks.artist_folder(None, "Album/x.mp3") == ""
