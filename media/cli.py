"""curator's command line: one subcommand per step."""

import os

from common.cli import (
    SCAN_SUBFOLDER_HELP, SCANNED_ROOT_HELP, add_check_parser,
    add_convert_parser, add_dir_arg, add_dry_run_arg, add_fields_arg,
    add_queue_arg, add_root_arg, add_subfolder_arg, build_parser, run_step,
)

from .apply import run_apply
from .art import ALBUM_ART_FILENAME, DEFAULT_ART_DIR, art_filename
from .checks import run_check
from .lookups import TMDB_KEY_ENV
from .music import QUEUE_FIELDS as TRACK_FIELDS
from .musicbrainz import CONTACT_ENV
from .rename import DEFAULT_SEASON_FOLDER, run_rename
from .scan import DEFAULT_SEASON_THRESHOLD, run_scan
from .subtitles import (
    API_KEY_ENV, DEFAULT_SUBTITLES_DIR, PASSWORD_ENV, USERNAME_ENV,
    subtitle_language,
)
from .transcode import DEFAULT_LUFS, run_convert, run_normalize
from .video import EPISODE_FIELDS, MOVIE_FIELDS

# Every queue field, for --fields.
ALL_FIELDS = tuple(dict.fromkeys(TRACK_FIELDS + EPISODE_FIELDS
                                 + MOVIE_FIELDS))
ROOT_HELP = "Root folder of the media library, at any depth."
SUBFOLDER_EXAMPLE = '"Music/Eagles" or "TV/Futurama/Season 02"'


def env_arg(subparser, flag, env_name, help_text):
  """A `flag` option defaulting to $`env_name`."""
  subparser.add_argument(
      flag, default=os.environ.get(env_name),
      help=f"{help_text} (default: ${env_name})",
  )


def add_lookup_args(scan_p):
  env_arg(scan_p, "--musicbrainz-contact", CONTACT_ENV,
          "Contact email/URL MusicBrainz requires")
  scan_p.add_argument(
      "--no-musicbrainz", action="store_true",
      help="Skip MusicBrainz; only folder names and filename track "
           "numbers are used for music.",
  )
  env_arg(scan_p, "--tmdb-api-key", TMDB_KEY_ENV,
          "TMDB API key for movie lookups")
  scan_p.add_argument(
      "--no-tvmaze", action="store_true",
      help="Don't look episodes up on TVmaze.",
  )
  scan_p.add_argument(
      "--season-threshold", type=int, default=DEFAULT_SEASON_THRESHOLD,
      metavar="N",
      help="Folders with more than N videos are tried as a TV season "
           "before a movie series; others the other way round "
           "(default: %(default)s)",
  )


def add_album_art_args(scan_p):
  scan_p.add_argument(
      "--no-art", action="store_true", help="Don't download album art.",
  )
  add_dir_arg(scan_p, "--art-dir", DEFAULT_ART_DIR,
              "Where to save downloaded album art")
  scan_p.add_argument(
      "--art-fn", default=ALBUM_ART_FILENAME, type=art_filename,
      help="Album art filename; its extension sets the image format, "
           "and albums that already have it are skipped "
           "(default: %(default)s)",
  )


def add_subtitle_args(scan_p):
  scan_p.add_argument(
      "--no-subs", action="store_true", help="Don't download subtitles.",
  )
  scan_p.add_argument(
      "--sub-lang", default="en", type=subtitle_language,
      help="Subtitle language as OpenSubtitles codes it, e.g. fr or "
           "pt-BR (default: %(default)s)",
  )
  add_dir_arg(scan_p, "--subs-dir", DEFAULT_SUBTITLES_DIR,
              "Where to save downloaded subtitles")
  env_arg(scan_p, "--opensubtitles-api-key", API_KEY_ENV,
          "OpenSubtitles API key")
  env_arg(scan_p, "--opensubtitles-username", USERNAME_ENV,
          "Optional OpenSubtitles login")
  env_arg(scan_p, "--opensubtitles-password", PASSWORD_ENV,
          "OpenSubtitles login password")


def add_scan_args(subparsers):
  scan_p = subparsers.add_parser(
      "scan", help="Look up metadata; queue changes, art and subtitles.",
  )
  add_root_arg(scan_p, ROOT_HELP)
  add_queue_arg(scan_p, "Where to write queued changes")
  add_fields_arg(scan_p, ALL_FIELDS, "art/subtitle downloading")
  add_subfolder_arg(scan_p, SUBFOLDER_EXAMPLE, SCAN_SUBFOLDER_HELP)
  add_lookup_args(scan_p)
  add_album_art_args(scan_p)
  add_subtitle_args(scan_p)


def add_apply_args(subparsers):
  apply_p = subparsers.add_parser(
      "apply", help="Write queued changes, art and subtitles to disk.",
  )
  add_root_arg(apply_p, SCANNED_ROOT_HELP)
  add_queue_arg(apply_p, "Queue file to apply")
  add_dir_arg(apply_p, "--art-dir", DEFAULT_ART_DIR,
              "Where scan saved album art")
  add_dir_arg(apply_p, "--subs-dir", DEFAULT_SUBTITLES_DIR,
              "Where scan saved subtitles")
  add_dry_run_arg(apply_p)


def add_normalize_args(subparsers):
  normalize_p = subparsers.add_parser(
      "normalize", help="Normalize every audio track's loudness.",
  )
  add_root_arg(normalize_p, ROOT_HELP)
  normalize_p.add_argument(
      "--lufs", type=float, default=DEFAULT_LUFS,
      help="Target loudness in LUFS (default: %(default)s)",
  )
  add_subfolder_arg(normalize_p, SUBFOLDER_EXAMPLE)
  add_dry_run_arg(normalize_p)


def add_convert_args(subparsers):
  add_convert_parser(
      subparsers, "Re-encode audio or remux video, keeping tags.",
      ROOT_HELP, ("wma", "mp3"), SUBFOLDER_EXAMPLE,
  )


def add_rename_args(subparsers):
  rename_p = subparsers.add_parser(
      "rename", help="Rename files from their tags.",
  )
  add_root_arg(rename_p, ROOT_HELP)
  rename_p.add_argument(
      "--tracks",
      help="Track template, e.g. '%%num - %%title'. Placeholders: %%num, "
           "%%title, %%artist (main artist), %%features (featured "
           "artists), %%album, %%ext.",
  )
  rename_p.add_argument(
      "--episodes",
      help="Episode template, e.g. 'S%%seasonE%%episode - %%title'. "
           "Placeholders: %%show, %%season, %%episode, %%title, %%ext.",
  )
  rename_p.add_argument(
      "--movies",
      help="Movie template, e.g. '%%title (%%year)'. Placeholders: "
           "%%series, %%title, %%year, %%ext.",
  )
  rename_p.add_argument(
      "--season-folders", nargs="?", const=DEFAULT_SEASON_FOLDER,
      metavar="TEMPLATE",
      help="Also rename season folders from their episodes' tags. "
           "Template defaults to 'Season %%season'. Placeholders: "
           "%%show, %%season.",
  )
  add_subfolder_arg(rename_p, SUBFOLDER_EXAMPLE)
  add_dry_run_arg(rename_p)


STEP_HANDLERS = {
    "scan": run_scan,
    "check": run_check,
    "apply": run_apply,
    "normalize": run_normalize,
    "convert": run_convert,
    "rename": run_rename,
}


def build_arg_parser(prog, doc):
  return build_parser(prog, doc, (
      add_scan_args, add_check_parser, add_apply_args,
      add_normalize_args, add_convert_args, add_rename_args,
  ))


def main(prog, doc, argv=None):
  return run_step(build_arg_parser(prog, doc), STEP_HANDLERS, argv)
