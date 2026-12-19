import os
import shutil
import socket
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

needs_ffmpeg = pytest.mark.skipif(
    not shutil.which("ffmpeg"), reason="ffmpeg not installed",
)


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
  """Fail any test that tries to reach a real API."""
  def refuse(*_args, **_kwargs):
    raise RuntimeError("tests must not use the network")
  monkeypatch.setattr(socket.socket, "connect", refuse)


@pytest.fixture(autouse=True)
def in_tmp_path(tmp_path, monkeypatch):
  """Run each test from its own folder, so tmp/ lands there."""
  monkeypatch.chdir(tmp_path)


@pytest.fixture(autouse=True)
def no_curator_env(monkeypatch):
  """Ignore the user's API keys and logins."""
  for name in list(os.environ):
    if name.startswith("CURATOR_"):
      monkeypatch.delenv(name)


def cli_args(*argv):
  """Parsed curator arguments, e.g. cli_args("apply", "root")."""
  from media.cli import build_arg_parser
  return build_arg_parser("curator", "").parse_args([str(a) for a in argv])


def scan_args(root, queue, *extra, **settings):
  """`scan` arguments plus `extra`, with env-only `settings` (e.g.
  tmdb_api_key="k") set as $CURATOR_* would."""
  args = cli_args("scan", root, queue, *extra)
  for name, value in settings.items():
    assert hasattr(args, name), name
    setattr(args, name, value)
  return args


@pytest.fixture
def feature_length(monkeypatch):
  """feature_length(*paths) makes scan see `paths` as movie length;
  other videos keep their real runtime."""
  from media import scan

  def set_long(*paths):
    real = scan.runtime_secs
    long = {Path(p) for p in paths}
    monkeypatch.setattr(scan, "runtime_secs", lambda path: (
        scan.ScanState.min_movie_secs if path in long else real(path)))
  return set_long


@pytest.fixture
def answer(monkeypatch):
  """answer("2") makes every check prompt pick option 2."""
  def set_answer(choice):
    monkeypatch.setattr("builtins.input", lambda _prompt: choice)
  return set_answer


def make_video(path, *metadata):
  """A short test video at `path`, with optional -metadata args."""
  path.parent.mkdir(parents=True, exist_ok=True)
  subprocess.run(
      [
          "ffmpeg", "-loglevel", "error", "-y",
          "-f", "lavfi", "-i", "testsrc2=duration=1:size=64x48:rate=5",
          "-c:v", "mpeg4", *metadata, str(path),
      ],
      check=True,
  )
  return path


def make_audio(path, *metadata, duration=0.2):
  """A short sine-wave audio file at `path`."""
  path.parent.mkdir(parents=True, exist_ok=True)
  subprocess.run(
      [
          "ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi",
          "-i", f"sine=duration={duration}", *metadata, str(path),
      ],
      check=True,
  )
  return path


def write_queue(path, text):
  path.write_text(f"# root: /nowhere\n{text}", encoding="utf-8")
  return path
