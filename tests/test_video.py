import argparse
import subprocess
from argparse import Namespace
from pathlib import Path

import pytest

from common.queue import load_queue
from media import (
    apply, checks, lookups, rename, scan, subtitles, transcode, video,
)

from conftest import (
    cli_args, make_video, needs_ffmpeg, scan_args, write_queue,
)
from media.rename import rename_video


@pytest.mark.parametrize("name, season", [
    ("Season 2", 2), ("S03", 3), ("season_04", 4), ("7", 7),
    ("Collection 1", 1), ("collection_02", 2), ("C3", 3),
    ("Specials", 0), ("Extras", None),
])
def test_season_from_dir(name, season):
  assert video.season_from_dir(name) == season


@pytest.mark.parametrize("stem, episode, title", [
    ("The Office - S01E03 - Health Care", 3, "Health Care"),
    ("show.1x12.Title", 12, "Title"),
    ("C01E01 An Episode", 1, "An Episode"),
    ("04 - The Alliance", 4, "The Alliance"),
    ("Episode 5", 5, ""),
    ("Pilot", None, "Pilot"),
])
def test_episode_parsing(stem, episode, title):
  assert video.episode_from_name(stem) == episode
  assert video.strip_episode_number(stem) == title


def test_movie_parsing():
  assert video.year_from_name("Heat (1995)") == 1995
  assert video.strip_year("Heat (1995)") == "Heat"
  assert video.year_from_name("Blade Runner 2049") is None


def test_guess_fields():
  assert video.guess_episode("Show/Season 1/S01E02 - Two.mkv") == {
      "show": "Show", "season": 1, "episode": 2, "title": "Two",
  }
  assert video.guess_episode(
      "Mythbusters/Collection 1/C01E01 An Episode.m4v") == {
      "show": "Mythbusters", "season": 1, "episode": 1,
      "title": "An Episode",
  }
  assert video.guess_movie("Harry Potter/Goblet (2005).mp4") == {
      "series": "Harry Potter", "title": "Goblet", "year": 2005,
  }


def test_guess_episode_season_from_filename():
  """A season folder that isn't named like one falls back on the
  filename's S01E02 token."""
  assert video.guess_episode("Show/Extras/S03E02 - Two.mkv")["season"] == 3


def test_match_episode():
  titles = {(1, 1): "Pilot", (1, 2): "Diversity Day", (2, 1): "Pilot"}
  by_number = {"season": 1, "episode": 2, "title": None}
  by_title = {"season": 2, "episode": None, "title": "pilot"}
  assert lookups.match_episode(by_number, titles) == (1, 2, "Diversity Day")
  assert lookups.match_episode(by_title, titles) == (2, 1, "Pilot")


def test_match_episode_checks_number_against_title():
  titles = {(1, 1): "George Carlin / Billy Preston, Janis Ian",
            (1, 2): "Paul Simon / Art Garfunkel"}
  guess = {"season": 1, "episode": 1}
  assert lookups.match_episode(dict(guess, title="George Carlin"), titles) \
      == (1, 1, titles[(1, 1)])
  # A misnumbered file is found by its title...
  assert lookups.match_episode(dict(guess, title="Paul Simon"), titles) == \
      (1, 2, titles[(1, 2)])
  # ...and a title matching nothing isn't overwritten.
  assert lookups.match_episode(dict(guess, title="Unrelated"), titles) is None
  assert lookups.match_episode(dict(guess, title=None), titles) == \
      (1, 1, titles[(1, 1)])


@needs_ffmpeg
def test_scan_leaves_disagreeing_episode(tmp_path, monkeypatch, capsys):
  root = tmp_path / "root"
  make_video(root / "Show" / "Season 1" / "1 - George Carlin.mkv")
  monkeypatch.setattr(lookups, "tvmaze_episodes", lambda show, local: (
      show, {(1, 1): "Piotr Adamczyk/Daria Zawiałow"},
  ))
  queue = tmp_path / "changes.yml"
  scan.run_scan(scan_args(root, queue))
  assert "TVmaze's S01E01 is 'Piotr Adamczyk/Daria Zawiałow', not " \
      "'George Carlin'" in capsys.readouterr().err
  # Listed as unknown (None), so apply leaves it alone.
  assert load_queue(queue)[
      "Show/Season 1/1 - George Carlin.mkv"]["title"] is None


@needs_ffmpeg
def test_scan_queues_whole_season(tmp_path, monkeypatch):
  root = tmp_path / "root"
  season = root / "Show" / "Season 1"
  make_video(season / "01 - Pilot.mkv", "-metadata", "show=Show",
             "-metadata", "season_number=1", "-metadata", "episode_sort=1",
             "-metadata", "title=Pilot")
  make_video(season / "02 - Diversity.mkv")
  make_video(root / "Other" / "Season 1" / "01 - Fine.mkv",
             "-metadata", "show=Other", "-metadata", "season_number=1",
             "-metadata", "episode_sort=1", "-metadata", "title=Fine")
  monkeypatch.setattr(lookups, "tvmaze_episodes", lambda show, local: (
      show, {(1, 1): "Pilot" if show == "Show" else "Fine",
             (1, 2): "Diversity Day"},
  ))
  queue = tmp_path / "changes.yml"
  scan.run_scan(scan_args(root, queue))
  assert set(load_queue(queue)) == {
      "Show/Season 1/01 - Pilot.mkv", "Show/Season 1/02 - Diversity.mkv",
  }


@needs_ffmpeg
def test_scan_subfolder_queues_every_video_in_it(tmp_path, monkeypatch):
  root = tmp_path / "root"
  make_video(root / "Show" / "Season 1" / "01 - Pilot.mkv")
  make_video(root / "Other" / "Season 1" / "01 - Fine.mkv",
             "-metadata", "show=Other", "-metadata", "season_number=1",
             "-metadata", "episode_sort=1", "-metadata", "title=Fine")
  make_video(root / "Other" / "Season 2" / "01 - Later.mkv")
  make_video(root / "Other" / "Loose (2001).mkv")
  monkeypatch.setattr(lookups, "tvmaze_episodes", lambda show, local: (
      show, {(1, 1): "Fine", (2, 1): "Later"},
  ))
  queue = tmp_path / "changes.yml"

  def scan_only(subfolder):
    scan.run_scan(scan_args(root, queue, "--only", subfolder))
    return set(load_queue(queue))

  # Already correct, but still queued.
  assert scan_only("Other/Season 1") == {"Other/Season 1/01 - Fine.mkv"}
  assert scan_only(str(root / "Other")) == {
      "Other/Loose (2001).mkv", "Other/Season 1/01 - Fine.mkv",
      "Other/Season 2/01 - Later.mkv",
  }
  with pytest.raises(SystemExit):
    scan_only("Missing")


def test_oshash(tmp_path):
  path = tmp_path / "zeros.bin"
  path.write_bytes(bytes(131072))
  assert subtitles.oshash(path) == "0000000000020000"
  path.write_bytes(b"\x01" + bytes(131071))
  assert subtitles.oshash(path) == "0000000000020001"


def test_pick_subtitle_prefers_hash_match():
  def result(file_id, downloads, match=False):
    attributes = {
        "download_count": downloads, "moviehash_match": match,
        "files": [{"file_id": file_id}],
    }
    return {"attributes": attributes}
  results = [result(1, 900), result(2, 5, match=True), result(3, 50)]
  assert subtitles.pick_subtitle(results) == 2
  assert subtitles.pick_subtitle(results[::2]) == 1
  assert subtitles.pick_subtitle([]) is None


def run_check(queue):
  return checks.run_check(Namespace(queue=queue))


def test_check_episode_warnings(tmp_path, answer, capsys):
  queue = write_queue(tmp_path / "q.yml", (
      "Show/Season 1/S01E01 - Pilot.mkv:\n"
      "  show: Show\n  season: 1\n  episode: 1\n  title: Pilot\n"
      "Show/Season 1/S02E03 - Pilot.mkv:\n"
      "  show: Shoe\n  season: 1\n  episode: 1\n  title: Pilot\n"
  ))
  answer("2")
  run_check(queue)
  out = capsys.readouterr().out
  assert "same title 'Pilot'" in out
  assert "same episode number 1" in out
  assert "disagree on show" in out
  assert "filename says season 2, but season is 1" in out


def test_check_movie_warnings(tmp_path, answer, capsys):
  queue = write_queue(tmp_path / "q.yml", (
      "Heat/Heat (1995).mkv:\n  series: Heat\n  title: Heat\n"
      "  year: 1995\n"
      "Heat/Other.mkv:\n  series: Heat\n  title: ''\n  year: 3000\n"
  ))
  answer("2")
  run_check(queue)
  out = capsys.readouterr().out
  assert "Heat (1995)" not in out
  assert "title is blank" in out
  assert "year 3000 looks wrong" in out


@needs_ffmpeg
@pytest.mark.parametrize("ext", [".mkv", ".mp4", ".avi"])
def test_tag_round_trip(tmp_path, ext):
  path = make_video(tmp_path / f"v{ext}")
  fields = {"series": "Harry Potter", "title": "Goblet", "year": 2005}
  video.write_tags(path, fields)
  tags = video.read_tags(path)
  assert {k: tags[k] for k in fields} == fields


@needs_ffmpeg
def test_scan_and_apply(tmp_path, monkeypatch, feature_length):
  root = tmp_path / "root"
  make_video(root / "Show" / "Season 1" / "02 - Diversity.mkv")
  feature_length(make_video(root / "Heat" / "Heat (1995).mp4",
                            "-metadata", "title=Heat"))
  monkeypatch.setattr(lookups, "tvmaze_episodes", lambda show, local: (
      show, {(1, 2): "Diversity Day"},
  ))
  queue = tmp_path / "changes.yml"
  args = scan_args(root, queue)
  scan.run_scan(args)
  entries = load_queue(queue)
  movie = {"type": "movie", "series": "Heat", "title": "Heat",
           "year": 1995}
  episode_fields = {
      "type": "episode", "show": "Show", "season": 1, "episode": 2,
      "title": "Diversity Day",
  }
  assert entries == {
      "Heat/Heat (1995).mp4": movie,
      "Show/Season 1/02 - Diversity.mkv": episode_fields,
  }
  apply.run_apply(cli_args("apply", root, queue))
  episode = root / "Show" / "Season 1" / "02 - Diversity.mkv"
  assert video.read_tags(episode)["title"] == "Diversity Day"
  queue.unlink()  # a fresh scan, not a resumed one
  scan.run_scan(args)
  assert load_queue(queue) == {}


@needs_ffmpeg
def test_embed_subtitle_and_rename(tmp_path):
  path = make_video(tmp_path / "Show" / "Season 1" / "e.mkv",
                    "-metadata", "title=Pilot",
                    "-metadata", "episode_sort=1",
                    "-metadata", "season_number=1")
  srt = b"1\n00:00:00,000 --> 00:00:00,500\nHi\n"
  assert subtitles.save_subtitle(path, srt, "en") == path
  assert subtitles.has_subtitles(path, "en")
  assert not subtitles.has_subtitles(path, "fr")
  avi = make_video(tmp_path / "Movie" / "m.avi", "-metadata", "title=M")
  assert subtitles.save_subtitle(avi, srt, "en") == Path(
      tmp_path / "Movie" / "m.en.srt")
  rename_video(path, "S%seasonE%episode %title", video.read_tags(path))
  rename_video(avi, "%title (x)", video.read_tags(avi))
  assert (tmp_path / "Show" / "Season 1" / "S01E01 Pilot.mkv").exists()
  assert (tmp_path / "Movie" / "M (x).en.srt").exists()


@needs_ffmpeg
def test_write_tags_to_m4v_with_chapter_track(tmp_path):
  chapters = tmp_path / "chapters.txt"
  chapters.write_text(";FFMETADATA1\n[CHAPTER]\nTIMEBASE=1/1000\n"
                      "START=0\nEND=500\ntitle=Opening\n")
  source = make_video(tmp_path / "source.mp4")
  path = tmp_path / "Heat" / "Heat.m4v"
  path.parent.mkdir()
  subprocess.run(
      ["ffmpeg", "-loglevel", "error", "-i", str(source),
       "-i", str(chapters), "-map_chapters", "1", "-c", "copy", str(path)],
      check=True,
  )
  video.write_tags(path, {"series": "Heat", "title": "Heat", "year": 1995})
  assert video.read_tags(path)["title"] == "Heat"
  out = subprocess.run(
      ["ffprobe", "-v", "error", "-show_entries", "chapter_tags=title",
       "-of", "csv=p=0", str(path)],
      capture_output=True, text=True, check=True,
  ).stdout
  assert out.strip() == "Opening"


@needs_ffmpeg
def test_convert_keeps_streams_and_tags(tmp_path, capsys):
  root = tmp_path / "root"
  path = make_video(root / "Heat" / "Heat.mkv")
  video.write_tags(path, {"series": "Heat", "title": "Heat", "year": 1995})
  subtitles.save_subtitle(path, b"1\n00:00:00,000 --> 00:00:00,500\nHi\n", "en")
  transcode.run_convert(Namespace(
      root=str(root), from_ext="mkv", to_ext="mp4", dry_run=False,
      subfolder=None,
  ))
  assert "1 file(s) converted, 0 error(s)" in capsys.readouterr().out
  mp4 = path.with_suffix(".mp4")
  assert not path.exists()
  assert video.read_tags(mp4) == {
      "show": None, "season": None, "episode": None, "title": "Heat",
      "series": "Heat", "year": 1995,
  }
  assert subtitles.has_subtitles(mp4, "en")


@needs_ffmpeg
def test_convert_failure_keeps_original(tmp_path, capsys):
  root = tmp_path / "root"
  path = make_video(root / "Heat" / "Heat.mkv")
  transcode.run_convert(Namespace(
      root=str(root), from_ext="mkv", to_ext="webm", dry_run=False,
      subfolder=None,
  ))
  out, err = capsys.readouterr()
  assert "Failed to convert" in err
  assert "0 file(s) converted, 1 error(s)" in out
  assert path.exists()
  assert list(path.parent.iterdir()) == [path]


@needs_ffmpeg
def test_run_rename(tmp_path, capsys):
  root = tmp_path / "root"
  episode = make_video(root / "Show" / "Season 1" / "e.mkv")
  movie = make_video(root / "Heat" / "m.mkv")
  video.write_tags(episode, {"show": "Show", "season": 1, "episode": 2,
                           "title": "Two"})
  video.write_tags(movie, {"series": "Heat", "title": "Heat", "year": 1995})
  args = cli_args("rename", root)
  rename.run_rename(args)
  assert "nothing to do" in capsys.readouterr().err
  args.episodes = "%show S%seasonE%episode %title"
  rename.run_rename(args)
  assert (root / "Show" / "Season 1" / "Show S01E02 Two.mkv").exists()
  assert movie.exists()
  args.movies = "%title (%year)"
  rename.run_rename(args)
  assert (root / "Heat" / "Heat (1995).mkv").exists()


@needs_ffmpeg
def test_run_rename_season_folders(tmp_path, capsys):
  root = tmp_path / "root"
  episode = make_video(root / "Show" / "S1" / "e.mkv")
  video.write_tags(episode, {"show": "Show", "season": 1, "episode": 2,
                           "title": "Two"})
  mixed = root / "Show" / "Mixed"
  for name, season in (("a.mkv", 2), ("b.mkv", 3)):
    video.write_tags(make_video(mixed / name),
                   {"show": "Show", "season": season})
  make_video(root / "Heat" / "m.mkv")
  args = cli_args("rename", root, "--episodes", "E%episode",
                  "--seasons", "--dry-run")
  rename.run_rename(args)
  out, err = capsys.readouterr()
  assert "Would rename: S1 -> Season 01" in out
  assert "disagree" in err and "Mixed" in err
  assert episode.exists()
  args.dry_run = False
  rename.run_rename(args)
  assert (root / "Show" / "Season 01" / "E02.mkv").exists()
  assert mixed.is_dir()
  assert (root / "Heat" / "m.mkv").exists()


@needs_ffmpeg
def test_run_rename_subfolder(tmp_path):
  root = tmp_path / "root"
  for show in ("Show", "Other"):
    video.write_tags(make_video(root / show / "S1" / "e.mkv"),
                   {"show": show, "season": 1, "episode": 2})
  movie = make_video(root / "Heat" / "m.mkv")
  rename.run_rename(cli_args(
      "rename", root, "--episodes", "E%episode", "--movies", "%title",
      "--seasons", "--only", root / "Show",
  ))
  assert (root / "Show" / "Season 01" / "E02.mkv").exists()
  assert (root / "Other" / "S1" / "e.mkv").exists()
  assert movie.exists()


@needs_ffmpeg
def test_convert_subfolder(tmp_path, capsys):
  root = tmp_path / "root"
  make_video(root / "Show" / "Season 1" / "e.mkv")
  make_video(root / "Show" / "Season 2" / "f.mkv")
  transcode.run_convert(Namespace(
      root=str(root), from_ext="mkv", to_ext="mp4", dry_run=True,
      subfolder="Show/Season 2",
  ))
  out = capsys.readouterr().out
  assert "f.mkv -> f.mp4" in out and "e.mkv" not in out


@needs_ffmpeg
def test_runtime_secs(tmp_path):
  path = make_video(tmp_path / "v.mkv")
  assert video.runtime_secs(path) == pytest.approx(1, abs=0.5)
  (tmp_path / "bad.mkv").write_text("not a video")
  assert video.runtime_secs(tmp_path / "bad.mkv") is None


@needs_ffmpeg
def test_write_tags_warns_about_unsupported_fields(tmp_path, capsys):
  path = make_video(tmp_path / "Show" / "Season 1" / "e.avi")
  video.write_tags(path, {"show": "Show", "season": 1, "episode": 2,
                        "title": "Two"})
  assert ".avi can't store show, season, episode" in \
      capsys.readouterr().err
  assert video.read_tags(path)["title"] == "Two"


@needs_ffmpeg
def test_scan_without_tvmaze_match_uses_filename(tmp_path, monkeypatch,
                                                 capsys):
  root = tmp_path / "root"
  make_video(root / "Show" / "Season 3" / "S03E07 - Seven.mkv")
  queue = tmp_path / "q.yml"
  scan.run_scan(scan_args(root, queue))
  assert "No TVmaze match found" in capsys.readouterr().err
  assert load_queue(queue) == {"Show/Season 3/S03E07 - Seven.mkv": {
      "type": "episode", "show": "Show", "season": 3, "episode": 7,
      "title": None,
  }}


@needs_ffmpeg
def test_dry_runs_change_nothing(tmp_path, capsys):
  root = tmp_path / "root"
  movie = make_video(root / "Heat" / "m.mkv", "-metadata", "title=Heat")
  sidecar = root / "Heat" / "m.en.srt"
  sidecar.write_text("subs")
  before = movie.read_bytes()
  queue = tmp_path / "q.yml"
  queue.write_text(f"# root: {root.resolve()}\n"
                   "Heat/m.mkv: {series: Heat, title: Heat, year: 1995}\n")

  apply.run_apply(cli_args("apply", root, queue, "--dry-run"))
  transcode.run_convert(Namespace(root=str(root), from_ext="mkv", to_ext="mp4",
                            dry_run=True, subfolder=None))
  rename.run_rename(cli_args("rename", root, "--movies", "%title",
                            "--dry-run"))

  out = capsys.readouterr().out
  assert f"Would apply: {movie}\n  series: Heat\n" in out
  assert "Would convert: m.mkv -> m.mp4" in out
  assert "Would rename: m.en.srt -> Heat.en.srt" in out
  assert "Would rename: m.mkv -> Heat.mkv" in out
  assert movie.read_bytes() == before
  assert sorted(p.name for p in movie.parent.iterdir()) == \
      ["m.en.srt", "m.mkv"]


@needs_ffmpeg
@pytest.mark.parametrize("sidecar, found", [
    ("v.srt", True), ("v.en.srt", True), ("v.eng.srt", True),
    ("v.en.ass", True), ("v.vtt", True), ("v.fr.srt", False),
    ("v.en.forced.srt", True), ("v.en-US.srt", True),
    ("other.en.srt", False),
])
def test_has_subtitles_sidecars(tmp_path, sidecar, found):
  video = make_video(tmp_path / "v.mkv")
  (tmp_path / sidecar).write_text("subs")
  assert subtitles.has_subtitles(video, "en") == found


@needs_ffmpeg
@pytest.mark.parametrize("ext, language, found", [
    (".mkv", "eng", True), (".mkv", "en-US", True), (".mkv", None, True),
    (".mp4", None, True), (".mkv", "fre", False),
])
def test_has_subtitles_embedded(tmp_path, ext, language, found):
  srt = tmp_path / "s.srt"
  srt.write_text("1\n00:00:00,000 --> 00:00:00,500\nHi\n")
  video = tmp_path / f"v{ext}"
  codec = "srt" if ext == ".mkv" else "mov_text"
  tags = ["-metadata:s:s:0", f"language={language}"] if language else []
  make_video(video, "-i", str(srt), "-map", "0", "-map", "1",
             "-c:s", codec, *tags)
  assert subtitles.has_subtitles(video, "en") == found


@needs_ffmpeg
def test_rename_moves_all_sidecars(tmp_path):
  movie = make_video(tmp_path / "Heat" / "m.mkv", "-metadata", "title=Heat")
  for name in ("m.srt", "m.en.ass"):
    (movie.parent / name).write_text("subs")
  rename_video(movie, "%title", video.read_tags(movie))
  assert sorted(p.name for p in movie.parent.iterdir()) == \
      ["Heat.en.ass", "Heat.mkv", "Heat.srt"]


@pytest.mark.parametrize("text, code", [
    ("en", "en"), ("FR", "fr"), ("pt-br", "pt-BR"), (" zh-CN ", "zh-CN"),
])
def test_subtitle_language(text, code):
  assert subtitles.subtitle_language(text) == code


@pytest.mark.parametrize("text", ["english", "e", "en_US", "pt-BRA", ""])
def test_subtitle_language_rejects(text):
  with pytest.raises(argparse.ArgumentTypeError):
    subtitles.subtitle_language(text)


def test_regional_language_codes():
  assert subtitles.language_codes("pt-BR") == ("pt-BR", "pt", "por")
  assert subtitles.iso639_2("pt-BR") == "por"
  assert subtitles.iso639_2("de") == "ger"
  assert subtitles.iso639_2("xx") == "xx"
