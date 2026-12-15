"""argparse and environment helpers shared by every step."""

import argparse
import os
import sys
from pathlib import Path

# Working files live here, relative to the current directory -- NOT
# inside root.
DEFAULT_TMP_DIR = "tmp"
DEFAULT_QUEUE_FILE = str(Path(DEFAULT_TMP_DIR) / "changes.yml")
SCANNED_ROOT_HELP = "Root folder the queue was scanned from."
SECS_PER_MINUTE = 60


def env_minutes(name, default):
  """$name, a whole number of minutes (else `default`), in seconds.
  Exits if it isn't one."""
  text = os.environ.get(name, "").strip()
  if not text:
    return default * SECS_PER_MINUTE
  if not text.isdigit():
    sys.exit(f"Error: ${name} must be a whole number of minutes, "
             f"not {text!r}.")
  return int(text) * SECS_PER_MINUTE


def add_root_arg(subparser, help_text):
  subparser.add_argument("root", help=help_text)


def add_queue_arg(subparser, help_text):
  subparser.add_argument(
      "queue", nargs="?", default=DEFAULT_QUEUE_FILE,
      help=f"{help_text} (default: %(default)s)",
  )


def add_dry_run_arg(subparser):
  subparser.add_argument(
      "--dry-run", action="store_true",
      help="Print what would change without changing anything.",
  )


def parse_fields(text, choices):
  """"title, genre" -> ("title", "genre"), each one of `choices`."""
  fields = []
  for part in text.split(","):
    field = part.strip().lower()
    if not field:
      continue
    if field not in choices:
      raise argparse.ArgumentTypeError(
          f"unknown field {field!r} (choose from "
          f"{', '.join(choices)})"
      )
    if field not in fields:
      fields.append(field)
  if not fields:
    raise argparse.ArgumentTypeError("no fields given")
  return tuple(fields)


def add_fields_arg(subparser, choices, skipped):
  """`--fields "title, genre"`: scan just these queue fields.
  `skipped` names the downloads --fields also turns off."""
  subparser.add_argument(
      "--fields", metavar="FIELDS",
      type=lambda text: parse_fields(text, choices),
      help="Only look for changes to these comma-separated fields "
           f"({', '.join(choices)}); the queue holds just them, and "
           f"{skipped} is skipped.",
  )


SCAN_SUBFOLDER_HELP = (
    " Every file in it is queued, even if already correct."
)


def add_subfolder_arg(subparser, example, extra=""):
  """`--only PATH`: work on only one folder of the library.
  `example` names a folder; `extra` is appended to the help."""
  subparser.add_argument(
      "--only", metavar="PATH", dest="subfolder",
      help=f"Only work on this folder inside root (e.g. {example}), "
           f"given relative to root or as a path.{extra}",
  )


def add_check_parser(subparsers):
  check_p = subparsers.add_parser(
      "check", help="Sanity-check a queued changes file.",
  )
  add_queue_arg(check_p, "Queue file to check")


def build_parser(prog, doc, adders):
  """Top-level parser with one subcommand per `adders` callable."""
  parser = argparse.ArgumentParser(
      prog=prog, description=doc,
      formatter_class=argparse.RawDescriptionHelpFormatter,
  )
  subparsers = parser.add_subparsers(dest="step", required=True)
  for add in adders:
    add(subparsers)
  return parser


def run_step(parser, handlers, argv=None):
  args = parser.parse_args(argv)
  return handlers[args.step](args)


def add_convert_parser(subparsers, help_text, root_help, example,
                       subfolder_example):
  """`convert <root> <from> <to>`; `example` is e.g. ("wma", "mp3"),
  `subfolder_example` as for add_subfolder_arg."""
  convert_p = subparsers.add_parser("convert", help=help_text)
  add_root_arg(convert_p, root_help)
  convert_p.add_argument(
      "from_ext", metavar="from",
      help=f"Source extension, e.g. {example[0]}",
  )
  convert_p.add_argument(
      "to_ext", metavar="to", help=f"Target extension, e.g. {example[1]}",
  )
  add_subfolder_arg(convert_p, subfolder_example)
  add_dry_run_arg(convert_p)
