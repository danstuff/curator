"""The `rip` step: listen for discs and rip each one as it's
inserted, until the user presses q or Ctrl+C."""

import glob
import os
import select
import stat
import sys
import termios
import threading
import time
import tty
from contextlib import contextmanager
from pathlib import Path

from common.ui import warn

from .disc import has_media
from .musicbrainz import CONTACT_ENV, configure_musicbrainz
from .ripper import (
    RIP_LOG, RipContext, RipLog, Runner, Stopped, cdrom_id_command, have,
    probe, rip_disc, settings_from_env,
)

DRIVE_GLOB = "/dev/sr*"
# Drive check interval.
POLL_SECS = 5
# Wait for an inserted disc to spin up.
SETTLE_SECS = 10
# Seconds to wait for stopped rips to wind down.
JOIN_SECS = 10
QUIT_KEYS = ("q", "Q")


# ---------------------------------------------------------------------------
# Dependencies
# ---------------------------------------------------------------------------

def missing_tools(settings):
  """(errors, warnings) about missing tools and drive access."""
  errors, warnings = [], []
  if not have("HandBrakeCLI"):
    errors.append("missing HandBrakeCLI: apt install handbrake-cli")
  if not (cdrom_id_command() or have("udevadm")):
    errors.append("missing udevadm: needed to detect discs")
  if settings.eject and not have("eject"):
    errors.append("missing eject: apt install eject, or set "
                  "CURATOR_RIP_EJECT=false")
  for tool, why in (
      ("cdparanoia", "audio CDs will fail"),
      ("cd-info", "audio CDs won't be named (apt install libcdio-utils)"),
      ("blkid", "video and data discs won't be named"),
  ):
    if not have(tool):
      warnings.append(f"missing {tool}: {why}")
  if settings.audio_format == "flac" and not have("flac"):
    warnings.append("missing flac: audio will be left as wav")
  if not settings.musicbrainz_contact:
    warnings.append(f"no ${CONTACT_ENV}: CDs are named from CD-Text")
  for dev in drives():
    if not os.access(dev, os.R_OK):
      warnings.append(f"can't read {dev} (join the cdrom group)")
  return errors, warnings


def drive_node(dev):
  """Identifies `dev`'s device node, which is new each time the drive
  reconnects."""
  return os.stat(dev).st_ino


def drives():
  """Every optical drive's device path."""
  return [
      dev for dev in sorted(glob.glob(DRIVE_GLOB))
      if stat.S_ISBLK(os.stat(dev).st_mode)
  ]


# ---------------------------------------------------------------------------
# Watching drives
# ---------------------------------------------------------------------------

class Watcher:
  """Starts one background rip per disc insertion."""

  def __init__(self, ctx):
    self.ctx = ctx
    # {drive: its node} for drives whose current disc was handled.
    self.seen = {}
    self.threads = {}

  def check_drive(self, dev):
    thread = self.threads.get(dev)
    if thread and thread.is_alive():
      return
    self.threads.pop(dev, None)
    if not has_media(probe(self.ctx, dev)):
      self.seen.pop(dev, None)
      return
    # A drive that reconnects under the same name gets a new node, and
    # its disc needs its interrupted rip resumed.
    node = drive_node(dev)
    if self.seen.get(dev) == node:
      return
    self.seen[dev] = node
    self.ctx.log(f"{dev}: disc detected")
    thread = threading.Thread(target=self.rip, args=(dev,), daemon=True)
    self.threads[dev] = thread
    thread.start()

  def rip(self, dev):
    try:
      self.ctx.runner.sleep(SETTLE_SECS)
      rip_disc(self.ctx, dev)
    except Stopped:
      self.ctx.log(f"{dev}: rip stopped, reinsert the disc to resume")
    except Exception as exc:
      self.ctx.log(f"{dev}: rip FAILED: {exc}")

  def busy(self):
    return [t for t in self.threads.values() if t.is_alive()]

  def stop(self):
    """Stop every rip and wait briefly for them to wind down."""
    running = self.busy()
    self.ctx.runner.stop()
    deadline = time.monotonic() + JOIN_SECS
    for thread in running:
      thread.join(max(0, deadline - time.monotonic()))


@contextmanager
def key_reader():
  """A function waiting up to `secs` for a keypress, returning it or
  None. Keys are read unbuffered while the context is open."""
  if not sys.stdin.isatty():
    yield lambda secs: time.sleep(secs)
    return
  fd = sys.stdin.fileno()
  saved = termios.tcgetattr(fd)
  tty.setcbreak(fd)

  def read_key(secs):
    ready, _w, _x = select.select([sys.stdin], [], [], secs)
    return sys.stdin.read(1) if ready else None

  try:
    yield read_key
  finally:
    termios.tcsetattr(fd, termios.TCSADRAIN, saved)


def listen(watcher, read_key):
  """Check the drives every POLL_SECS until q is pressed."""
  # Deliberately unbounded: listening runs until the user quits.
  while True:
    for dev in drives():
      watcher.check_drive(dev)
    if read_key(POLL_SECS) in QUIT_KEYS:
      return


# ---------------------------------------------------------------------------
# The step
# ---------------------------------------------------------------------------

def check_tools(settings):
  """Warn about optional tools; exit if a required one is missing."""
  errors, warnings = missing_tools(settings)
  for message in warnings:
    warn(message)
  if errors:
    sys.exit("Error: " + "; ".join(errors))


def run_rip(args):
  """Rip discs into args.root as they're inserted, until q/Ctrl+C."""
  settings = settings_from_env(CONTACT_ENV)
  check_tools(settings)
  if settings.musicbrainz_contact:
    configure_musicbrainz(settings.musicbrainz_contact)
  root = Path(args.root).absolute()
  root.mkdir(parents=True, exist_ok=True)
  ctx = RipContext(root, settings, Runner(), RipLog())
  watcher = Watcher(ctx)
  print(f"Listening for discs (press q to exit)... Log: {RIP_LOG}")
  ctx.log(f"listening for discs, output to {root}")
  try:
    with key_reader() as read_key:
      listen(watcher, read_key)
  except KeyboardInterrupt:
    pass
  finally:
    if watcher.busy():
      ctx.log("stopping rips; reinsert their discs to resume")
    watcher.stop()
    ctx.log("stopped listening")
