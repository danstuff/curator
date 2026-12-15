"""curator's command line: one subcommand per step."""

import argparse
import os

from common.cli import (
    SCAN_SUBFOLDER_HELP, SCANNED_ROOT_HELP, add_check_parser,
    add_convert_parser, add_dry_run_arg, add_fields_arg,
    add_queue_arg, add_root_arg, add_subfolder_arg, build_parser, run_step,
)

from .apply import run_apply
from .art import ART_DIR
from .checks import run_check
from .lookups import TMDB_KEY_ENV
from .music import QUEUE_FIELDS as SONG_FIELDS
from .musicbrainz import CONTACT_ENV
from .rename import DEFAULT_SEASON_FOLDER, run_rename
from .rip import run_rip
from .ripper import (
    AUDIO_FORMAT_ENV, AUDIO_FORMATS, DEFAULT_MIN_VIDEO_MINUTES,
    DEFAULT_PRESET, DEFAULT_VIDEO_FORMAT, EJECT_ENV, INPROGRESS_DIR,
    MIN_VIDEO_LENGTH_ENV, POST_CMD_ENV, PRESET_ENV, RIP_LOG,
    VIDEO_FORMAT_ENV,
)
from .scan import (
    DEFAULT_MIN_MOVIE_MINUTES, MIN_MOVIE_LENGTH_ENV, run_scan,
)
from .subtitles import (
    API_KEY_ENV, DEFAULT_SUB_LANG, PASSWORD_ENV, SUBTITLES_DIR,
    USERNAME_ENV, subtitle_language,
)
from .transcode import DEFAULT_LUFS, run_convert, run_normalize
from .tweak import run_tweak
from .video import EPISODE_FIELDS, MOVIE_FIELDS

# Every queue field, for --fields.
ALL_FIELDS = tuple(dict.fromkeys(SONG_FIELDS + EPISODE_FIELDS
                                 + MOVIE_FIELDS))
ROOT_HELP = "Root folder of the media library, at any depth."
SUBFOLDER_EXAMPLE = '"Music/Eagles" or "TV/Futurama/Season 02"'


SCAN_EPILOG = f"""\
environment variables:
  {CONTACT_ENV}  your email/URL, required by MusicBrainz
                               (no MusicBrainz lookups or art without it)
  {TMDB_KEY_ENV}         TMDB API key, for movie lookups
  {API_KEY_ENV}  OpenSubtitles API key, for --subs
  {USERNAME_ENV} / _PASSWORD  optional OpenSubtitles
                               login, for a higher download quota
  {MIN_MOVIE_LENGTH_ENV}     folders whose median video runs this many
                               minutes are tried as movies before TV
                               (default: {DEFAULT_MIN_MOVIE_MINUTES})
"""


RIP_EPILOG = f"""\
Video DVDs/Blu-rays are encoded with HandBrakeCLI (every title at least
${MIN_VIDEO_LENGTH_ENV} long, minus any "Play All"), audio CDs ripped
with cdparanoia and named from MusicBrainz or CD-Text, and other discs
imaged to .iso. Unfinished rips wait in <root>/{INPROGRESS_DIR} and
resume when their disc is reinserted. Log: {RIP_LOG}

environment variables:
  {PRESET_ENV}        HandBrake preset (default: {DEFAULT_PRESET})
  {VIDEO_FORMAT_ENV}  video container (default: {DEFAULT_VIDEO_FORMAT})
  {AUDIO_FORMAT_ENV}  {" or ".join(AUDIO_FORMATS)} (default: {AUDIO_FORMATS[0]})
  {EJECT_ENV}         eject finished discs (default: true)
  {POST_CMD_ENV}      run as CMD DIR video|audio|data after each rip
  {MIN_VIDEO_LENGTH_ENV}  minutes a video title needs to be ripped
                            (default: {DEFAULT_MIN_VIDEO_MINUTES})
  {CONTACT_ENV}  names CDs via MusicBrainz
"""


def env_settings():
  """Scan settings read only from environment variables."""
  env = os.environ.get
  return {
      "musicbrainz_contact": env(CONTACT_ENV),
      "tmdb_api_key": env(TMDB_KEY_ENV),
      "opensubtitles_api_key": env(API_KEY_ENV),
      "opensubtitles_username": env(USERNAME_ENV),
      "opensubtitles_password": env(PASSWORD_ENV),
  }


def add_scan_args(subparsers):
  scan_p = subparsers.add_parser(
      "scan", help="Look up metadata; queue changes, art and subtitles.",
      epilog=SCAN_EPILOG,
      formatter_class=argparse.RawDescriptionHelpFormatter,
  )
  add_root_arg(scan_p, ROOT_HELP)
  add_queue_arg(scan_p, "Where to write queued changes")
  add_fields_arg(scan_p, ALL_FIELDS, "art/subtitle downloading")
  add_subfolder_arg(scan_p, SUBFOLDER_EXAMPLE, SCAN_SUBFOLDER_HELP)
  scan_p.add_argument(
      "--art", action="store_true",
      help=f"Download missing album art to {ART_DIR}.",
  )
  scan_p.add_argument(
      "--subs", nargs="?", const=DEFAULT_SUB_LANG, metavar="LANG",
      type=subtitle_language,
      help=f"Download missing subtitles to {SUBTITLES_DIR}, in LANG as "
           f"OpenSubtitles codes it, e.g. fr or pt-BR (default: "
           f"{DEFAULT_SUB_LANG}).",
  )
  scan_p.set_defaults(**env_settings())


def add_apply_args(subparsers):
  apply_p = subparsers.add_parser(
      "apply", help="Write queued changes, art and subtitles to disk.",
  )
  add_root_arg(apply_p, SCANNED_ROOT_HELP)
  add_queue_arg(apply_p, "Queue file to apply")
  add_dry_run_arg(apply_p)


def add_tweak_args(subparsers):
  tweak_p = subparsers.add_parser(
      "tweak", help="Edit files' tags in $EDITOR, then write the changes.",
  )
  tweak_p.add_argument("path", help="A media file, or a folder of them.")
  add_dry_run_arg(tweak_p)


def add_rip_args(subparsers):
  rip_p = subparsers.add_parser(
      "rip", help="Rip discs as they're inserted, until q is pressed.",
      epilog=RIP_EPILOG,
      formatter_class=argparse.RawDescriptionHelpFormatter,
  )
  add_root_arg(rip_p, "Folder to put finished rips in.")


def add_normalize_args(subparsers):
  normalize_p = subparsers.add_parser(
      "normalize", help="Normalize every song's loudness.",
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
      "--songs",
      help="Song template, e.g. '%%num - %%title'. Placeholders: %%num, "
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
      "--seasons", nargs="?", const=DEFAULT_SEASON_FOLDER,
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
    "tweak": run_tweak,
    "rip": run_rip,
}


def build_arg_parser(prog, doc):
  return build_parser(prog, doc, (
      add_scan_args, add_check_parser, add_apply_args,
      add_tweak_args, add_rip_args, add_normalize_args, add_convert_args,
      add_rename_args,
  ))


def main(prog, doc, argv=None):
  return run_step(build_arg_parser(prog, doc), STEP_HANDLERS, argv)
