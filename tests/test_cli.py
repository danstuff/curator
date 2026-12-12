"""curator's argument parsing and step dispatch."""

import subprocess
import sys

import pytest

from media import cli

from conftest import REPO, cli_args

STEPS = ("scan", "check", "apply", "normalize", "convert", "rename")


@pytest.mark.parametrize("step", STEPS)
def test_cli_help(step, capsys):
  with pytest.raises(SystemExit) as exit_info:
    cli_args(step, "-h")
  assert exit_info.value.code == 0
  assert step in capsys.readouterr().out


def test_cli_dispatch(monkeypatch):
  calls = []
  monkeypatch.setitem(cli.STEP_HANDLERS, "scan", calls.append)
  monkeypatch.setenv("CURATOR_OPENSUBTITLES_API_KEY", "from-env")
  cli.main("curator", "", ["scan", "/media", "--sub-lang", "PT-br"])
  args = calls[0]
  assert (args.root, args.sub_lang) == ("/media", "pt-BR")
  assert args.opensubtitles_api_key == "from-env"
  assert args.season_threshold == 8
  assert (args.subs_dir, args.art_dir) == ("tmp/subtitles", "tmp/art")
  assert not (args.no_subs or args.no_art)


def test_scan_fields_arg():
  args = cli_args("scan", "r", "--fields", "title, genre, year")
  assert args.fields == ("title", "genre", "year")
  assert cli_args("scan", "r").fields is None
  with pytest.raises(SystemExit):
    cli_args("scan", "r", "--fields", "bogus")


def test_only_arg_sets_subfolder():
  assert cli_args("scan", "r", "--only", "Eagles").subfolder == "Eagles"
  assert cli_args("rename", "r").subfolder is None


def test_rename_templates():
  args = cli_args("rename", "r", "--tracks", "%num", "--season-folders")
  assert (args.tracks, args.episodes, args.movies) == ("%num", None, None)
  assert args.season_folders == "Season %season"
  args = cli_args("rename", "r", "--season-folders", "S%season")
  assert args.season_folders == "S%season"
  assert cli_args("rename", "r").season_folders is None


def test_script_runs():
  result = subprocess.run(
      [sys.executable, str(REPO / "curator"), "-h"],
      capture_output=True, text=True, check=True,
  )
  assert "usage: curator" in result.stdout
