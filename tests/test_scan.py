"""Telling seasons from movie series, and scanning mixed libraries."""

from pathlib import Path

import pytest

from common.queue import load_queue
from media import checks, lookups, scan
from media.kinds import EPISODE, MOVIE

from conftest import (
    cli_args, make_audio, make_video, needs_ffmpeg, scan_args,
)


HOUR = 60 * 60


def videos(count):
  return [Path(f"Show/Season 1/S01E{i:02}.mkv") for i in range(count)]


@pytest.mark.parametrize("runtimes, order", [
    ([HOUR - 1], (EPISODE, MOVIE)),
    ([HOUR], (MOVIE, EPISODE)),
    ([1300, 1350, 7000], (EPISODE, MOVIE)),
    ([1300, 7000, 7000], (MOVIE, EPISODE)),
    ([None, 1300], (EPISODE, MOVIE)),
    ([None], (MOVIE, EPISODE)),
    ([], (MOVIE, EPISODE)),
])
def test_lookup_order_by_median_runtime(runtimes, order):
  assert scan.lookup_order(runtimes, HOUR) == order


@needs_ffmpeg
def test_scan_min_movie_length_env(tmp_path, monkeypatch):
  root = tmp_path / "root"
  make_video(root / "Movies" / "Heat (1995).mkv")
  queue = tmp_path / "q.yml"
  monkeypatch.setenv("CURATOR_MIN_MOVIE_LENGTH", "0")
  scan.run_scan(scan_args(root, queue))
  assert load_queue(queue)["Movies/Heat (1995).mkv"]["type"] == "movie"
  monkeypatch.setenv("CURATOR_MIN_MOVIE_LENGTH", "an hour")
  with pytest.raises(SystemExit, match="CURATOR_MIN_MOVIE_LENGTH"):
    scan.run_scan(scan_args(root, queue))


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


@pytest.mark.parametrize("secs, episodes, movies, kind, calls", [
    (1300, True, True, EPISODE, [EPISODE]),
    (1300, False, True, MOVIE, [EPISODE, MOVIE]),
    (HOUR, True, True, MOVIE, [MOVIE]),
    (HOUR, True, False, EPISODE, [MOVIE, EPISODE]),
    (1300, False, False, EPISODE, [EPISODE, MOVIE]),
    (HOUR, False, False, MOVIE, [MOVIE, EPISODE]),
])
def test_video_kind_fallback(monkeypatch, capsys, secs, episodes, movies,
                             kind, calls):
  made = fake_fits(monkeypatch, episodes, movies)
  monkeypatch.setattr(scan, "runtime_secs", lambda _path: secs)
  assert scan.video_kind(Path("Show/Season 1"), videos(2),
                         state()) == kind
  assert made == calls
  neither = "neither TVmaze nor TMDB" in capsys.readouterr().err
  assert neither == (not (episodes or movies))


def test_video_kind_without_lookups(monkeypatch):
  made = fake_fits(monkeypatch, True, True)
  monkeypatch.setattr(scan, "runtime_secs", lambda _path: 1300)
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
def test_scan_mixed_library(tmp_path, monkeypatch, answer, capsys,
                            feature_length):
  root = tmp_path / "root"
  album = root / "Music" / "Artist" / "Album"
  make_audio(album / "01 - One.mp3")
  make_audio(album / "02 - Two.mp3")
  make_video(album / "Making Of.mkv")
  season = root / "TV" / "Show" / "Season 1"
  titles = {(1, n): f"Part {chr(ord('A') + n)}" for n in range(1, 10)}
  for (_season, number), title in titles.items():
    make_video(season / f"S01E{number:02} - {title}.mkv")
  feature_length(make_video(root / "Movies" / "Heat (1995).mkv"))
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
  assert checks.group_key("A/B/Disc 2/x.mp3", {"type": "song"}) == \
      Path("A/B")
  assert checks.group_key("A/B/Disc 2/x.mkv", {"type": "episode"}) == \
      Path("A/B/Disc 2")


def test_artist_folder():
  assert checks.artist_folder("/lib/Artist", "Album/x.mp3") == "Artist"
  assert checks.artist_folder(None, "Album/x.mp3") == ""
  assert checks.artist_folder("/lib", "Artist/Album/Disc 2/x.mp3") \
      == "Artist"


def make_three_albums(root):
  """Albums A and C have wrong album tags; B's is right."""
  for album, tag in (("A", "x"), ("B", "B"), ("C", "x")):
    make_audio(root / "Art" / album / f"01 - {album}.mp3",
               "-metadata", f"album={tag}")


def album_scan_args(root, queue):
  return scan_args(root, queue, "--fields", "album")


@needs_ffmpeg
def test_interrupted_scan_resumes(tmp_path, monkeypatch, capsys):
  root = tmp_path / "root"
  make_three_albums(root)
  queue = tmp_path / "q.yml"
  real_compute = scan.compute_scan_change
  scanned, interrupt = [], ["01 - C.mp3"]

  def compute(root_, path, *rest):
    if path.name in interrupt:
      interrupt.remove(path.name)
      raise KeyboardInterrupt
    scanned.append(path.name)
    return real_compute(root_, path, *rest)

  monkeypatch.setattr(scan, "compute_scan_change", compute)
  with pytest.raises(SystemExit, match="Run the same scan again"):
    scan.run_scan(album_scan_args(root, queue))
  assert set(load_queue(queue)) == {"Art/A/01 - A.mp3"}
  # B waited for C, in case C was B's next disc, so it's scanned again.
  assert "# unchanged: Art" not in queue.read_text()

  scanned.clear()
  scan.run_scan(album_scan_args(root, queue))
  assert scanned == ["01 - B.mp3", "01 - C.mp3"]
  assert "# unchanged: Art/B (song)" in queue.read_text()
  assert "resuming" in capsys.readouterr().err
  resumed_queue = load_queue(queue)
  queue.unlink()
  monkeypatch.setattr(scan, "compute_scan_change", real_compute)
  scan.run_scan(album_scan_args(root, queue))
  assert resumed_queue == load_queue(queue)
  assert set(resumed_queue) == {"Art/A/01 - A.mp3", "Art/C/01 - C.mp3"}


@needs_ffmpeg
def test_finished_scan_rerun_queues_nothing_new(tmp_path, capsys):
  root = tmp_path / "root"
  make_three_albums(root)
  queue = tmp_path / "q.yml"
  scan.run_scan(album_scan_args(root, queue))
  first = queue.read_text()
  scan.run_scan(album_scan_args(root, queue))
  assert queue.read_text() == first
  assert "0 entries (0 with pending changes) written to " \
      f"{queue}, after 2 from the earlier scan" in capsys.readouterr().out


@needs_ffmpeg
def test_resume_refuses_other_root(tmp_path):
  root = tmp_path / "root"
  make_three_albums(root)
  queue = tmp_path / "q.yml"
  scan.run_scan(album_scan_args(root, queue))
  (tmp_path / "other").mkdir()
  with pytest.raises(SystemExit):
    scan.run_scan(album_scan_args(tmp_path / "other", queue))
