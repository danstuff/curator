"""Online lookups for videos: TVmaze (episodes) and TMDB (movies)."""

from common.files import iter_dirs, iter_files
from common.http import USER_AGENT, cached, fetch_json
from common.text import (
    FUZZY_MATCH_THRESHOLD, FUZZY_SAME_ENOUGH, best_fuzzy_match,
    fuzzy_ratio, leading_int, titles_agree,
)
from common.ui import warn

from .kinds import is_video
from .video import guess_episode

TVMAZE_SEARCH_URL = "https://api.tvmaze.com/search/shows"
TVMAZE_EPISODES_URL = "https://api.tvmaze.com/shows/{}/episodes"
# Same-named TVmaze shows (e.g. a revival) compared against local files.
MAX_TVMAZE_CANDIDATES = 5
TMDB_SEARCH_URL = "https://api.themoviedb.org/3/search/movie"
TMDB_KEY_ENV = "CURATOR_TMDB_API_KEY"


def tvmaze_search(show):
  """TVmaze's shows for `show`, best first."""
  results = fetch_json(
      TVMAZE_SEARCH_URL, {"q": show}, {"User-Agent": USER_AGENT},
  )
  return [r["show"] for r in results]


def tvmaze_titles(show_id):
  """{(season, episode): title} of TVmaze show `show_id`."""
  episodes = fetch_json(
      TVMAZE_EPISODES_URL.format(show_id), None,
      {"User-Agent": USER_AGENT},
  )
  return {
      (ep["season"], ep["number"]): ep["name"]
      for ep in episodes if ep.get("number") is not None
  }


def episode_evidence(local, titles):
  """How well `titles` fits `local` episode guesses: (filename titles
  agreeing, season/episode numbers that exist)."""
  keys = [(g, (g["season"], g["episode"])) for g in local]
  return (
      sum(key in titles and bool(g["title"])
          and titles_agree(g["title"], titles[key]) for g, key in keys),
      sum(key in titles for _g, key in keys),
  )


def tvmaze_episodes(show, local=()):
  """(TVmaze's show name, {(season, episode): title}), or None. Among
  shows named `show` (an original and its revival, say), the one best
  fitting `local` episode guesses; ties go to TVmaze's ranking."""
  candidates = tvmaze_search(show)
  if not candidates:
    return None
  same_name = [
      c for c in candidates
      if fuzzy_ratio(c["name"], show) >= FUZZY_SAME_ENOUGH
  ][:MAX_TVMAZE_CANDIDATES]
  if len(same_name) < 2:
    best = (same_name or candidates)[0]
    return best["name"], tvmaze_titles(best["id"])
  scored = [(c["name"], tvmaze_titles(c["id"])) for c in same_name]
  return max(scored, key=lambda pair: episode_evidence(local, pair[1]))


def local_episodes(show_dir):
  """guess_episode of every video under `show_dir`'s season
  folders."""
  if show_dir is None or not show_dir.is_dir():
    return []
  return [
      guess_episode(video)
      for season in iter_dirs(show_dir)
      for video in filter(is_video, iter_files(season))
  ]


def tmdb_search(query, year, api_key):
  params = {"query": query, "api_key": api_key}
  if year:
    params["year"] = year
  return fetch_json(TMDB_SEARCH_URL, params).get("results") or []


def tmdb_score(result, targets):
  """How close `result`'s title or original title is to any of
  `targets`."""
  return max(
      fuzzy_ratio(result.get(key), target)
      for key in ("title", "original_title") for target in targets
  )


def release_order(result):
  """Sort key putting older results first and undated ones last."""
  date = result.get("release_date") or ""
  return not date, date


def best_tmdb_result(results, targets):
  """The result closest to any of `targets`, the oldest if several tie
  (an original over its remake), or None if nothing reaches
  FUZZY_MATCH_THRESHOLD."""
  scored = [(tmdb_score(r, targets), r) for r in results]
  best_score = max((score for score, _ in scored), default=0.0)
  if best_score < FUZZY_MATCH_THRESHOLD:
    return None
  tied = [r for score, r in scored if score == best_score]
  return min(tied, key=release_order)


def tmdb_movie(title, year, api_key, series=None):
  """{"title", "year"} of TMDB's closest match, or None. Searches
  "<series> <title>" first, since a title like "A New Hope" alone
  finds other movies before "Star Wars"."""
  targets = [title]
  if series and fuzzy_ratio(series, title) < FUZZY_SAME_ENOUGH:
    targets.append(f"{series} {title}")
  for query in reversed(targets):
    best = best_tmdb_result(tmdb_search(query, year, api_key), targets)
    if best:
      return {
          "title": best.get("title"),
          "year": leading_int((best.get("release_date") or "")[:4]),
      }
  return None


def show_episodes(show, args, cache, show_dir=None):
  """{(season, episode): title} for `show`, or None. `show_dir`'s
  videos pick between same-named shows."""
  result = cached(
      cache, ("tvmaze", show),
      lambda: tvmaze_episodes(show, local_episodes(show_dir)),
      f"TVmaze lookup for {show!r}",
  )
  if result is None:
    return None
  name, titles = result
  ratio = fuzzy_ratio(name, show)
  if ratio < FUZZY_MATCH_THRESHOLD:
    warn(f"TVmaze matched {name!r} for folder {show!r}; ignoring it. "
         f"Rename the folder to the show's full name.")
    return None
  if ratio < FUZZY_SAME_ENOUGH:
    warn(f"TVmaze matched {name!r} for folder {show!r}.")
  return titles


def match_episode(guess, titles):
  """(season, episode, title) from `titles` for a guessed episode,
  or None. By number if the filename's title (if any) agrees, else by
  fuzzy title."""
  season = guess["season"]
  key = (season, guess["episode"])
  if key in titles and (not guess["title"]
                        or titles_agree(guess["title"], titles[key])):
    return (*key, titles[key])
  if not guess["title"]:
    return None
  in_season = {k: t for k, t in titles.items() if k[0] == season}
  best = best_fuzzy_match(in_season, guess["title"])
  return (*best, titles[best]) if best else None


def match_movie(guess, args, cache):
  """TMDB's {"title", "year"} for a guessed movie, or None."""
  if not args.tmdb_api_key:
    return None
  series, title, year = guess["series"], guess["title"], guess["year"]
  match = cached(
      cache, ("tmdb", series, title, year),
      lambda: tmdb_movie(title, year, args.tmdb_api_key, series),
      f"TMDB lookup for {title!r}",
  )
  if match and fuzzy_ratio(match["title"], title) < FUZZY_SAME_ENOUGH:
    warn(f"TMDB matched {match['title']!r} for {series}/{title}.")
  return match
