"""TVmaze, TMDB and OpenSubtitles code, with HTTP faked out."""

import io
import json
from argparse import Namespace
from urllib.error import HTTPError

import pytest

from common.http import USER_AGENT
from common.queue import load_queue
from media import apply, lookups, scan, subtitles
from media.subtitles import SUBTITLES_DIR

from conftest import cli_args, make_video, needs_ffmpeg, scan_args

SRT = b"1\n00:00:00,000 --> 00:00:00,500\nHello\n"
EPISODES = [
    {"season": 1, "number": 1, "name": "Pilot"},
    {"season": 1, "number": 2, "name": "Diversity Day"},
    {"season": 0, "number": None, "name": "Unnumbered special"},
]


class FakeApi:
  """Stands in for fetch_json/fetch, answering by URL suffix and
  recording every call as (url, params, headers, body)."""

  def __init__(self, routes):
    self.routes = routes
    self.calls = []

  def fetch_json(self, url, params=None, headers=None, body=None):
    self.calls.append((url, params or {}, headers or {}, body))
    for suffix, respond in self.routes.items():
      if url.endswith(suffix):
        return respond(params or {}, body)
    raise AssertionError(f"unexpected request to {url}")

  def fetch(self, url, params=None, headers=None, body=None):
    self.calls.append((url, params or {}, headers or {}, body))
    return SRT

  def requests_to(self, suffix):
    return [c for c in self.calls if c[0].endswith(suffix)]


@pytest.fixture
def fake_api(monkeypatch):
  def install(**routes):
    api = FakeApi({
        "/" + name.replace("_", "/"): respond
        for name, respond in routes.items()
    })
    for module in (lookups, subtitles):
      monkeypatch.setattr(module, "fetch_json", api.fetch_json)
    monkeypatch.setattr(subtitles, "fetch", api.fetch)
    return api
  return install


def subtitle(file_id, hash_match=False, downloads=1, **feature):
  return {"attributes": {
      "moviehash_match": hash_match, "download_count": downloads,
      "files": [{"file_id": file_id}], "feature_details": feature,
  }}


# ---------------------------------------------------------------------------
# Metadata lookups
# ---------------------------------------------------------------------------

def tvmaze_api(fake_api, shows, episodes=None, premiered=None):
  """TVmaze answering a search with `shows` ({id: name}), premiering
  on `premiered[id]` (default none), and each show's episodes with
  `episodes[id]` (default EPISODES)."""
  episodes, premiered = episodes or {}, premiered or {}
  api = fake_api(shows=lambda params, body: [
      {"score": 1, "show": {"id": i, "name": n,
                            "premiered": premiered.get(i)}}
      for i, n in shows.items()
  ])
  for show_id in shows:
    api.routes[f"/shows/{show_id}/episodes"] = (
        lambda params, body, i=show_id: episodes.get(i, EPISODES))
  return api


def test_tvmaze_episodes(fake_api):
  api = tvmaze_api(fake_api, {1: "The Office", 2: "Office Space"})
  name, titles = lookups.tvmaze_episodes("the office")
  assert name == "The Office"
  assert titles == {(1, 1): "Pilot", (1, 2): "Diversity Day"}
  url, params, headers, _body = api.calls[0]
  assert url == lookups.TVMAZE_SEARCH_URL and params == {"q": "the office"}
  assert headers["User-Agent"] == USER_AGENT
  # Only one show is named "the office", so only its episodes load.
  assert [c[0] for c in api.calls[1:]] == [
      "https://api.tvmaze.com/shows/1/episodes"]


def test_tvmaze_unknown_show(fake_api):
  tvmaze_api(fake_api, {})
  assert lookups.tvmaze_episodes("nope") is None


REVIVAL = [{"season": 1, "number": 1, "name": "My Return"},
           {"season": 1, "number": 2, "name": "My 2nd First Day"}]
ORIGINAL = [{"season": 1, "number": 1, "name": "My First Day"},
            {"season": 1, "number": 2, "name": "My Mentor"},
            {"season": 2, "number": 1, "name": "My Overkill"}]


@pytest.mark.parametrize("files", [
    ["Season 1/S01E02 My Mentor.m4v"],      # by title
    ["Season 1/S01E01.m4v", "Season 2/S02E01.m4v"],   # by numbers
])
def test_tvmaze_episodes_picks_between_same_named_shows(
        fake_api, tmp_path, files):
  tvmaze_api(fake_api, {84836: "Scrubs", 532: "Scrubs"},
             {84836: REVIVAL, 532: ORIGINAL})
  for file in files:
    (tmp_path / "Scrubs" / file).parent.mkdir(parents=True,
                                             exist_ok=True)
    (tmp_path / "Scrubs" / file).touch()
  titles = lookups.show_episodes("Scrubs", Namespace(), {},
                             tmp_path / "Scrubs")
  assert titles[(1, 2)] == "My Mentor"


SCRUBS_PREMIERES = {84836: "2026-02-25", 532: "2001-10-02"}


def test_tvmaze_episodes_ties_go_to_oldest(fake_api):
  tvmaze_api(fake_api, {84836: "Scrubs", 532: "Scrubs"},
             {84836: REVIVAL, 532: ORIGINAL}, SCRUBS_PREMIERES)
  assert lookups.tvmaze_episodes("Scrubs")[1][(1, 2)] == "My Mentor"


def test_tvmaze_episodes_ties_prefer_dated_shows(fake_api):
  tvmaze_api(fake_api, {84836: "Scrubs", 532: "Scrubs"},
             {84836: REVIVAL, 532: ORIGINAL}, {84836: "2026-02-25"})
  assert lookups.tvmaze_episodes("Scrubs")[1][(1, 2)] == "My 2nd First Day"


def test_tvmaze_episodes_evidence_beats_age(fake_api, tmp_path):
  tvmaze_api(fake_api, {84836: "Scrubs", 532: "Scrubs"},
             {84836: REVIVAL, 532: ORIGINAL}, SCRUBS_PREMIERES)
  season = tmp_path / "Scrubs" / "Season 1"
  season.mkdir(parents=True)
  (season / "S01E01 My Return.m4v").touch()
  titles = lookups.show_episodes("Scrubs", Namespace(), {},
                                 tmp_path / "Scrubs")
  assert titles[(1, 2)] == "My 2nd First Day"


def test_show_episodes_warns_on_other_show(fake_api, capsys):
  api = tvmaze_api(fake_api, {1: "The Office"})
  args = Namespace()
  cache = {}
  assert lookups.show_episodes("Office", args, cache)[(1, 1)] == "Pilot"
  assert "TVmaze matched 'The Office' for folder 'Office'" in \
      capsys.readouterr().err
  assert lookups.show_episodes("Office", args, cache)
  assert len(api.calls) == 2  # search + episodes, then cached


def test_show_episodes_ignores_unrelated_show(fake_api, capsys):
  tvmaze_api(fake_api, {1: "SNL Polska"})
  assert lookups.show_episodes("SNL", Namespace(), {}) is None
  assert "TVmaze matched 'SNL Polska' for folder 'SNL'; ignoring it" in \
      capsys.readouterr().err


def test_lookup_failure_is_cached_as_none(fake_api, capsys):
  def server_error(*_args):
    raise HTTPError("url", 500, "Oops", {}, None)
  api = fake_api(shows=server_error)
  args, cache = Namespace(), {}
  assert lookups.show_episodes("X", args, cache) is None
  assert lookups.show_episodes("X", args, cache) is None
  assert len(api.calls) == 1
  assert "TVmaze lookup for 'X' failed" in capsys.readouterr().err


def test_tmdb_movie(fake_api):
  api = fake_api(movie=lambda params, body: {"results": [
      {"title": "Heat", "release_date": "1995-12-15"},
      {"title": "Heat 2", "release_date": ""},
  ]})
  assert lookups.tmdb_movie("heat", 1995, "key") == {
      "title": "Heat", "year": 1995,
  }
  assert api.calls[0][1] == {"query": "heat", "api_key": "key",
                             "year": 1995}


def test_tmdb_prefers_older_of_tied_titles(fake_api):
  fake_api(movie=lambda params, body: {"results": [
      {"title": "RoboCop", "release_date": ""},
      {"title": "RoboCop", "release_date": "2014-02-07"},
      {"title": "RoboCop", "release_date": "1987-07-17"},
      {"title": "RoboCop 2", "release_date": "1990-06-22"},
  ]})
  assert lookups.tmdb_movie("RoboCop", None, "key") == {
      "title": "RoboCop", "year": 1987,
  }


def test_tmdb_prefers_closer_title_over_older(fake_api):
  fake_api(movie=lambda params, body: {"results": [
      {"title": "RoboCop", "release_date": "1987-07-17"},
      {"title": "RoboCop 2", "release_date": "1990-06-22"},
  ]})
  assert lookups.tmdb_movie("RoboCop 2", None, "key")["year"] == 1990


def test_tmdb_dated_result_beats_undated_tie(fake_api):
  fake_api(movie=lambda params, body: {"results": [
      {"title": "Heat"},
      {"title": "Heat", "release_date": "1995-12-15"},
  ]})
  assert lookups.tmdb_movie("Heat", None, "key")["year"] == 1995


def test_tmdb_no_results(fake_api):
  api = fake_api(movie=lambda params, body: {"results": []})
  assert lookups.tmdb_movie("zzz", None, "key") is None
  assert "year" not in api.calls[0][1]


def test_tmdb_searches_with_series_first(fake_api):
  def search(params, body):
    if params["query"] == "Star Wars A New Hope":
      return {"results": [
          {"title": "Star Wars", "release_date": "1977-05-25"},
      ]}
    return {"results": [
        {"title": "A Christmas in New Hope", "release_date": "2009-12-05"},
        {"title": "Star Wars", "release_date": "1977-05-25"},
    ]}
  api = fake_api(movie=search)
  assert lookups.tmdb_movie("A New Hope", None, "key", "Star Wars") == {
      "title": "Star Wars", "year": 1977,
  }
  assert len(api.calls) == 1


def test_tmdb_falls_back_to_title_search(fake_api):
  def search(params, body):
    if params["query"] == "Marvel Iron Man":
      return {"results": []}
    return {"results": [
        {"title": "Iron Man", "release_date": "2008-04-30"},
    ]}
  api = fake_api(movie=search)
  assert lookups.tmdb_movie("Iron Man", None, "key", "Marvel")["title"] == \
      "Iron Man"
  assert [c[1]["query"] for c in api.calls] == \
      ["Marvel Iron Man", "Iron Man"]


def test_tmdb_rejects_dissimilar_results(fake_api):
  fake_api(movie=lambda params, body: {"results": [
      {"title": "Something Else Entirely", "release_date": "2001-01-01"},
  ]})
  assert lookups.tmdb_movie("A New Hope", None, "key", "Star Wars") is None


def test_tmdb_matches_original_title(fake_api):
  fake_api(movie=lambda params, body: {"results": [
      {"title": "Spirited Away", "original_title": "千と千尋の神隠し",
       "release_date": "2001-07-20"},
  ]})
  assert lookups.tmdb_movie("千と千尋の神隠し", None, "key")["title"] == \
      "Spirited Away"


def test_match_movie_warns_on_renamed_title(fake_api, capsys):
  fake_api(movie=lambda params, body: {"results": [
      {"title": "Star Wars", "release_date": "1977-05-25"},
  ]})
  guess = {"series": "Star Wars", "title": "A New Hope", "year": None}
  args = Namespace(tmdb_api_key="key")
  assert lookups.match_movie(guess, args, {})["title"] == "Star Wars"
  assert "TMDB matched 'Star Wars' for Star Wars/A New Hope." in \
      capsys.readouterr().err


@needs_ffmpeg
def test_scan_uses_tmdb(fake_api, tmp_path):
  fake_api(movie=lambda params, body: {"results": [{
      "title": "Harry Potter and the Philosopher's Stone",
      "release_date": "2001-11-16",
  }]})
  root = tmp_path / "root"
  make_video(root / "Harry Potter" / "Sorcerers Stone (2001).mkv")
  queue = tmp_path / "q.yml"
  scan.run_scan(scan_args(root, queue, tmdb_api_key="key"))
  assert load_queue(queue) == {
      "Harry Potter/Sorcerers Stone (2001).mkv": {
          "type": "movie", "series": "Harry Potter",
          "title": "Harry Potter and the Philosopher's Stone",
          "year": 2001,
      },
  }



@needs_ffmpeg
def test_scan_only_queues_given_fields(fake_api, tmp_path):
  api = fake_api(movie=lambda params, body: {"results": [{
      "title": "Harry Potter and the Philosopher's Stone",
      "release_date": "2001-11-16",
  }]})
  root = tmp_path / "root"
  make_video(root / "Harry Potter" / "Sorcerers Stone (2001).mkv")
  make_video(root / "Show" / "Season 2" / "S02E05 - X.mkv")
  queue = tmp_path / "q.yml"
  scan.run_scan(scan_args(root, queue, "--fields", "year", "--subs",
                          tmdb_api_key="key"))
  assert load_queue(queue) == {
      "Harry Potter/Sorcerers Stone (2001).mkv": {
          "type": "movie", "year": 2001,
      },
  }
  assert api.requests_to("/subtitles") == []  # --fields skips subtitles


@needs_ffmpeg
def test_scan_only_folder_fields_skips_lookups(fake_api, tmp_path,
                                               monkeypatch):
  api = fake_api()
  root = tmp_path / "root"
  make_video(root / "Show" / "Season 2" / "S02E05 - X.mkv")
  queue = tmp_path / "q.yml"
  scan.run_scan(scan_args(root, queue, "--fields", "show,season",
                          tmdb_api_key="key"))
  assert load_queue(queue) == {
      "Show/Season 2/S02E05 - X.mkv": {
          "type": "episode", "show": "Show", "season": 2,
      },
  }
  assert api.calls == []

# ---------------------------------------------------------------------------
# OpenSubtitles client
# ---------------------------------------------------------------------------

def test_opensubtitles_login_search_download(fake_api):
  api = fake_api(
      login=lambda params, body: {"token": "tok"},
      subtitles=lambda params, body: {"data": [subtitle(7)]},
      download=lambda params, body: {"link": "https://dl.example/7"},
  )
  client = subtitles.OpenSubtitles("key")
  client.login("user", "pass")
  results = client.search(languages="en", year=None, query="Heat")
  assert client.download(7) == SRT

  login, search, download, link = api.calls
  assert login[3] == {"username": "user", "password": "pass"}
  assert login[2]["Api-Key"] == "key"
  assert "Authorization" not in login[2]
  assert search[1] == {"languages": "en", "query": "Heat"}
  assert search[2]["Authorization"] == "Bearer tok"
  assert results[0]["attributes"]["files"] == [{"file_id": 7}]
  assert download[3] == {"file_id": 7}
  assert link[0] == "https://dl.example/7"


def test_opensubtitles_client_needs_key(capsys):
  assert subtitles.opensubtitles_client(
      Namespace(opensubtitles_api_key=None)) is None
  assert "no $CURATOR_OPENSUBTITLES_API_KEY" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# fingerprint
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# subtitles
# ---------------------------------------------------------------------------

def test_find_subtitle_prefers_hash_match(fake_api, monkeypatch):
  monkeypatch.setattr(subtitles, "oshash", lambda path: "abc")
  api = fake_api(subtitles=lambda params, body: {"data": [
      subtitle(1, downloads=99), subtitle(2, hash_match=True),
  ]})
  client = subtitles.OpenSubtitles("k")
  assert subtitles.find_subtitle(client, None, None, "en") == 2
  # A hash match means no fallback text search.
  assert len(api.calls) == 1
  assert api.calls[0][1] == {"languages": "en", "moviehash": "abc"}


def subtitle_scan_args(root, tmp_path, lang="en"):
  return scan_args(root, tmp_path / "q.yml", "--subs", lang,
                   opensubtitles_api_key="key")


def apply_args(root, tmp_path, *extra):
  return cli_args("apply", root, tmp_path / "q.yml", *extra)


LANGUAGES = {"data": [
    {"language_code": code, "language_name": code}
    for code in ("en", "fr", "pt-BR", "pt-PT", "zh-CN")
]}


def languages(_params, _body):
  return LANGUAGES


def subtitle_api(fake_api):
  """OpenSubtitles, plus TVmaze knowing "Show" S02E05."""
  return fake_api(
      infos_languages=languages,
      subtitles=lambda params, body: {
          "data": [] if "moviehash" in params else [subtitle(9)],
      },
      download=lambda params, body: {"link": "https://dl.example/9"},
      shows_1_episodes=lambda params, body: [
          {"season": 2, "number": 5, "name": "X"},
      ],
      search_shows=lambda params, body: [
          {"score": 1, "show": {"id": 1, "name": "Show"}},
      ],
  )


@needs_ffmpeg
def test_scan_downloads_subtitles(fake_api, tmp_path, capsys,
                                  feature_length):
  root = tmp_path / "root"
  episode = make_video(root / "Show" / "Season 2" / "S02E05 - X.mkv")
  feature_length(make_video(root / "Heat" / "Heat (1995).avi"))
  api = subtitle_api(fake_api)
  scan.run_scan(subtitle_scan_args(root, tmp_path))
  subs_dir = tmp_path / SUBTITLES_DIR
  assert (subs_dir / "Show" / "Season 2" / "S02E05 - X.en.srt"
          ).read_bytes() == SRT
  assert (subs_dir / "Heat" / "Heat (1995).en.srt").read_bytes() == SRT
  assert "2 subtitle file(s) downloaded" in capsys.readouterr().out
  assert not subtitles.has_subtitles(episode, "en")  # scan changes nothing

  searches = [c[1] for c in api.requests_to("/subtitles")
              if "query" in c[1]]
  assert {"languages": "en", "query": "Heat", "year": 1995,
          "type": "movie"} in searches
  assert {"languages": "en", "query": "Show", "season_number": 2,
          "episode_number": 5, "type": "episode"} in searches

  api.calls.clear()
  scan.run_scan(subtitle_scan_args(root, tmp_path))
  assert "2 already present" in capsys.readouterr().out
  assert api.requests_to("/download") == []


@needs_ffmpeg
def test_apply_embeds_subtitles(fake_api, tmp_path, capsys):
  root = tmp_path / "root"
  episode = make_video(root / "Show" / "Season 2" / "S02E05 - X.mkv")
  movie = make_video(root / "Heat" / "Heat (1995).avi")
  subtitle_api(fake_api)
  scan.run_scan(subtitle_scan_args(root, tmp_path))
  before = episode.read_bytes()

  apply.run_apply(apply_args(root, tmp_path, "--dry-run"))
  assert f"Would subtitle: {episode}" in capsys.readouterr().out
  assert episode.read_bytes() == before

  apply.run_apply(apply_args(root, tmp_path))
  assert "2 video(s) subtitled." in capsys.readouterr().out
  assert subtitles.has_subtitles(episode, "en")
  assert (movie.parent / "Heat (1995).en.srt").read_bytes() == SRT

  apply.run_apply(apply_args(root, tmp_path))
  assert "Keeping existing en subtitles" in capsys.readouterr().out
  assert len(subtitles.subtitle_streams(episode)) == 1


@needs_ffmpeg
def test_scan_stops_at_download_limit(fake_api, tmp_path, capsys):
  root = tmp_path / "root"
  make_video(root / "Heat" / "Heat (1995).mkv")
  make_video(root / "Ronin" / "Ronin (1998).mkv")

  def over_quota(params, body):
    message = {"message": "Quota renewed in 6 hours ", "remaining": -1}
    raise HTTPError("url", 406, "Not Acceptable", {},
                    io.BytesIO(json.dumps(message).encode()))
  api = subtitle_api(fake_api)
  api.routes["/download"] = over_quota
  scan.run_scan(subtitle_scan_args(root, tmp_path))
  out, err = capsys.readouterr()
  assert "download limit reached, stopping: Quota renewed in 6 hours" \
      in err
  assert len(api.requests_to("/download")) == 1
  assert "0 subtitle file(s) downloaded" in out
  assert not (tmp_path / SUBTITLES_DIR).exists()


@needs_ffmpeg
@pytest.mark.parametrize("queued", [
    "Heat.en.srt", "Heat.eng.srt", "Heat.en.forced.srt", "Heat.srt",
])
def test_scan_skips_queued_subtitles(fake_api, tmp_path, capsys,
                                     queued):
  root = tmp_path / "root"
  make_video(root / "Heat" / "Heat.mkv")
  srt = tmp_path / SUBTITLES_DIR / "Heat" / queued
  srt.parent.mkdir(parents=True)
  srt.write_bytes(SRT)
  api = subtitle_api(fake_api)
  scan.run_scan(subtitle_scan_args(root, tmp_path))
  assert "1 already present" in capsys.readouterr().out
  assert api.requests_to("/subtitles") == []


@needs_ffmpeg
def test_scan_subtitles_not_found(fake_api, tmp_path, capsys):
  root = tmp_path / "root"
  make_video(root / "Heat" / "Heat.mkv")
  fake_api(infos_languages=languages,
           subtitles=lambda params, body: {"data": []})
  scan.run_scan(subtitle_scan_args(root, tmp_path, lang="fr"))
  out, err = capsys.readouterr()
  assert "No fr subtitles found" in err
  assert "1 not found" in out
  assert not (tmp_path / SUBTITLES_DIR).exists()


def test_orphan_subtitle_is_reported(tmp_path, capsys):
  root = tmp_path / "root"
  (root / "Heat").mkdir(parents=True)
  srt = tmp_path / SUBTITLES_DIR / "Heat" / "Gone.en.srt"
  srt.parent.mkdir(parents=True)
  srt.write_bytes(SRT)
  assert subtitles.apply_subtitles(root, tmp_path / SUBTITLES_DIR, False) == 0
  assert "No video for queued subtitles" in capsys.readouterr().err


def test_verified_language(fake_api, capsys):
  fake_api(infos_languages=languages)
  client = subtitles.OpenSubtitles("k")
  assert subtitles.verified_language(client, "PT-br") == "pt-BR"
  with pytest.raises(SystemExit, match="no 'de' subtitles.*pt-BR"):
    subtitles.verified_language(client, "de")


def test_verified_language_unreachable(fake_api, capsys):
  def down(*_args):
    raise HTTPError("url", 503, "Down", {}, None)
  fake_api(infos_languages=down)
  client = subtitles.OpenSubtitles("k")
  assert subtitles.verified_language(client, "de") == "de"
  assert "using 'de' unchecked" in capsys.readouterr().err


@needs_ffmpeg
def test_scan_rejects_language_before_scanning(fake_api, tmp_path):
  root = tmp_path / "root"
  (root / "Heat").mkdir(parents=True)
  (root / "Heat" / "Heat.mkv").touch()
  api = fake_api(infos_languages=languages)
  with pytest.raises(SystemExit):
    scan.run_scan(subtitle_scan_args(root, tmp_path, lang="de"))
  assert not (tmp_path / "q.yml").exists()
  assert api.requests_to("/subtitles") == []


@needs_ffmpeg
def test_regional_subtitles(fake_api, tmp_path, capsys):
  root = tmp_path / "root"
  movie = make_video(root / "Heat" / "Heat (1995).mkv")
  api = subtitle_api(fake_api)
  scan.run_scan(subtitle_scan_args(root, tmp_path, lang="pt-BR"))
  assert api.calls[0][0].endswith("/infos/languages")
  assert all(c[1]["languages"] == "pt-BR"
             for c in api.requests_to("/subtitles"))
  srt = tmp_path / SUBTITLES_DIR / "Heat" / "Heat (1995).pt-BR.srt"
  assert srt.read_bytes() == SRT

  apply.run_apply(apply_args(root, tmp_path))
  streams = subtitles.subtitle_streams(movie)
  assert [s["tags"]["language"] for s in streams] == ["por"]
  assert subtitles.has_subtitles(movie, "pt-BR")
  assert not subtitles.has_subtitles(movie, "fr")
