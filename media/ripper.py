"""Ripping one optical disc: video DVD/BD -> HandBrakeCLI, audio CD
-> cdparanoia (+ flac), data -> .iso. Rips are built in
<root>/.inprogress and moved into root when done, into "Disc N"
folders when discs share a name; a failed rip resumes when its disc is
reinserted."""

import fcntl
import os
import shlex
import shutil
import subprocess
import sys
import threading
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

try:
  import musicbrainzngs
except ImportError:
  musicbrainzngs = None

try:
  from mutagen.flac import FLAC
except ImportError:
  FLAC = None

from common.cli import DEFAULT_TMP_DIR, SECS_PER_MINUTE, env_minutes

from .disc import (
    AUDIO_DISC, DATA_DISC, VIDEO_DISC, AudioMeta,
    disc_type, has_media, is_audio_disc, musicbrainz_disc_id, parse_cd_toc,
    parse_cd_tracks, parse_cdtext, parse_hb_titles, parse_props,
    release_names, safe_name, titles_to_rip,
)
from .music import DISC_FOLDER, disc_number

PRESET_ENV = "CURATOR_RIP_PRESET"
VIDEO_FORMAT_ENV = "CURATOR_RIP_VIDEO_FORMAT"
AUDIO_FORMAT_ENV = "CURATOR_RIP_AUDIO_FORMAT"
EJECT_ENV = "CURATOR_RIP_EJECT"
POST_CMD_ENV = "CURATOR_RIP_POST_CMD"
MIN_VIDEO_LENGTH_ENV = "CURATOR_MIN_VIDEO_LENGTH"
DEFAULT_PRESET = "Fast 720p30"
DEFAULT_VIDEO_FORMAT = "mkv"
AUDIO_FORMATS = ("flac", "wav")
DEFAULT_MIN_VIDEO_MINUTES = 8
BOOLEANS = {"true": True, "yes": True, "1": True,
            "false": False, "no": False, "0": False}

RIP_LOG = Path(DEFAULT_TMP_DIR) / "rip.log"
# HandBrake's per-file logs.
HANDBRAKE_LOG_DIR = Path(DEFAULT_TMP_DIR) / "rip"
INPROGRESS_DIR = ".inprogress"
# Holds the disc key of a rip, to find it again on reinsertion.
MARKER = ".curator-rip"
UDEV_CDROM_ID = ("/usr/lib/udev/cdrom_id", "/lib/udev/cdrom_id")
# Upper bound on "Disc N" folders sharing one name.
MAX_DISCS = 999

CD_SECTOR_BYTES = 2352
MIB = 1024 * 1024
EJECT_TRIES = 6
EJECT_RETRY_SECS = 5
# Seconds a stopped command gets to exit before it's killed.
KILL_AFTER_SECS = 5
# cdparanoia errors meaning the drive itself went away.
LOST_DRIVE_ERRORS = ("No such device", "No medium found")
# rip_track outcomes.
RIPPED, UNREADABLE, FAILED = "ripped", "unreadable", "failed"
# lock_work outcomes.
LOCKED, BUSY, FINISHED = "locked", "busy", "finished"
# How often a rip waiting for another to let go of its folder checks.
LOCK_POLL_SECS = 5


class Stopped(Exception):
  """The user quit while a rip was running."""


# ---------------------------------------------------------------------------
# Settings, logging and commands
# ---------------------------------------------------------------------------

@dataclass
class RipSettings:
  preset: str = DEFAULT_PRESET
  video_format: str = DEFAULT_VIDEO_FORMAT
  audio_format: str = AUDIO_FORMATS[0]
  eject: bool = True
  post_cmd: str = ""
  musicbrainz_contact: str = None
  min_video_secs: int = DEFAULT_MIN_VIDEO_MINUTES * SECS_PER_MINUTE


def env_choice(name, choices, default):
  """$name, lowercased, if one of `choices`; exits otherwise."""
  value = os.environ.get(name, "").strip().lower() or default
  if value not in choices:
    sys.exit(f"Error: ${name} must be one of {', '.join(choices)}, "
             f"not {value!r}.")
  return value


def settings_from_env(contact_env):
  """RipSettings from $CURATOR_RIP_*; exits on invalid values."""
  env = os.environ.get
  return RipSettings(
      preset=env(PRESET_ENV, "").strip() or DEFAULT_PRESET,
      video_format=env(VIDEO_FORMAT_ENV, "").strip().lstrip(".")
      or DEFAULT_VIDEO_FORMAT,
      audio_format=env_choice(AUDIO_FORMAT_ENV, AUDIO_FORMATS,
                              AUDIO_FORMATS[0]),
      eject=BOOLEANS[env_choice(EJECT_ENV, tuple(BOOLEANS), "true")],
      post_cmd=env(POST_CMD_ENV, "").strip(),
      musicbrainz_contact=env(contact_env),
      min_video_secs=env_minutes(MIN_VIDEO_LENGTH_ENV,
                                 DEFAULT_MIN_VIDEO_MINUTES),
  )


class RipLog:
  """Timestamped lines to the console and the rip log."""

  def __init__(self, path=RIP_LOG):
    self.path = Path(path)
    self.path.parent.mkdir(parents=True, exist_ok=True)
    self.lock = threading.Lock()

  def __call__(self, message):
    line = f"{datetime.now():%Y-%m-%d %H:%M:%S} {message}"
    with self.lock:
      print(line, flush=True)
      with open(self.path, "a", encoding="utf-8") as log_f:
        log_f.write(line + "\n")


class Runner:
  """Runs the rips' commands, so that quitting can stop them all."""

  def __init__(self):
    self.stopping = threading.Event()
    self.lock = threading.Lock()
    self.procs = set()

  def run(self, cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE):
    """CompletedProcess of `cmd` (text output); raises Stopped if
    stop() was called before or during it."""
    if self.stopping.is_set():
      raise Stopped
    proc = subprocess.Popen(
        [str(part) for part in cmd], stdin=subprocess.DEVNULL,
        stdout=stdout, stderr=stderr, text=True,
    )
    with self.lock:
      self.procs.add(proc)
    try:
      out, err = proc.communicate()
    finally:
      with self.lock:
        self.procs.discard(proc)
    if self.stopping.is_set():
      raise Stopped
    return subprocess.CompletedProcess(cmd, proc.returncode, out, err)

  def sleep(self, secs):
    """Wait `secs`, raising Stopped if stop() is called meanwhile."""
    if self.stopping.wait(secs):
      raise Stopped

  def stop(self):
    """Stop every running command, and any started later."""
    self.stopping.set()
    with self.lock:
      procs = list(self.procs)
    for proc in procs:
      proc.terminate()
    for proc in procs:
      try:
        proc.wait(KILL_AFTER_SECS)
      except subprocess.TimeoutExpired:
        proc.kill()


@dataclass
class RipContext:
  """What every rip shares."""
  root: Path
  settings: RipSettings
  runner: Runner
  log: RipLog
  # Held while a finished rip picks its folder and moves there.
  publish_lock: threading.Lock = field(default_factory=threading.Lock)

  @property
  def inprogress(self):
    return self.root / INPROGRESS_DIR

  def output(self, cmd):
    """stdout plus stderr of `cmd`, or "" if it couldn't run."""
    try:
      result = self.runner.run(cmd)
    except OSError:
      return ""
    return (result.stdout or "") + (result.stderr or "")


def have(command):
  return shutil.which(command) is not None


# ---------------------------------------------------------------------------
# Probing drives and discs
# ---------------------------------------------------------------------------

def cdrom_id_command():
  """cdrom_id, which asks the drive without closing an open tray, or
  None (udevadm's cached properties are the fallback)."""
  found = shutil.which("cdrom_id")
  if found:
    return found
  return next((p for p in UDEV_CDROM_ID if os.access(p, os.X_OK)), None)


def probe(ctx, dev):
  """{KEY: VALUE} media properties of drive `dev`."""
  cdrom_id = cdrom_id_command()
  if cdrom_id:
    return parse_props(ctx.output([cdrom_id, dev]))
  return parse_props(ctx.output(
      ["udevadm", "info", "--query=property", f"--name={dev}"]))


def blkid(ctx, dev, *tags):
  return ctx.output(["blkid", "-p", "-o", "value",
                     *(arg for tag in tags for arg in ("-s", tag)), dev])


def cd_info(ctx, dev):
  """cd-info's track list and CD-Text, without a CDDB lookup."""
  if not have("cd-info"):
    return ""
  return ctx.output([
      "cd-info", "--no-cddb", "--no-header", "--no-device-info",
      "--no-disc-mode", "--no-vcd", "--no-ioctl", dev,
  ])


def lookup_release(ctx, disc_id, track_count):
  """{track: names} and the release ID from MusicBrainz, or None."""
  if not (musicbrainzngs and ctx.settings.musicbrainz_contact):
    return None
  try:
    result = musicbrainzngs.get_releases_by_discid(
        disc_id, includes=["artist-credits", "recordings"], cdstubs=False,
    )
  except musicbrainzngs.WebServiceError:
    return None
  releases = (result.get("disc") or {}).get("release-list") or []
  if not releases:
    return None
  return (release_names(releases[0], disc_id, track_count),
          releases[0].get("id"))


def audio_meta(ctx, dev):
  """The CD's AudioMeta, from MusicBrainz or else CD-Text."""
  info = cd_info(ctx, dev)
  toc = parse_cd_toc(info)
  meta = AudioMeta(disc_id=musicbrainz_disc_id(toc) if toc else None)
  found = None
  if meta.disc_id:
    found = lookup_release(ctx, meta.disc_id, toc[1] - toc[0] + 1)
  if found:
    meta.names, meta.mbid = found
    ctx.log(f"{dev}: found \"{meta.name(0, 'title')}\" on MusicBrainz")
  else:
    ctx.log(f"{dev}: no MusicBrainz match, using CD-Text")
    meta.names = parse_cdtext(info)
  return meta


def hb_titles(ctx, dev):
  """[(title, seconds)] HandBrake finds on `dev`."""
  return parse_hb_titles(ctx.output(
      ["HandBrakeCLI", "-i", dev, "-t", "0", "--scan"]))


# ---------------------------------------------------------------------------
# Naming and resuming
# ---------------------------------------------------------------------------

def disc_name(ctx, dev, kind, meta):
  """Folder for the rip: "Artist/Album" for CDs, else the label."""
  if kind != AUDIO_DISC:
    return safe_name(blkid(ctx, dev, "LABEL").strip(), "disc")
  album_default = f"cd_{meta.disc_id}" if meta.disc_id else "Unknown Album"
  artist = safe_name(meta.name(0, "artist"), "Unknown Artist")
  return f"{artist}/{safe_name(meta.name(0, 'title'), album_default)}"


def disc_key(ctx, dev, kind, meta):
  """An ID for the disc, to find its unfinished rip, or None."""
  if kind == AUDIO_DISC:
    ident = meta.disc_id
  else:
    ident = " ".join(blkid(ctx, dev, "UUID", "LABEL").split())
  return f"{kind} {ident}" if ident else None


def timestamped(name):
  return f"{name}_{datetime.now():%Y%m%d_%H%M%S}"


def work_name(ctx, name):
  """`name`, with a timestamp added if another rip is using it."""
  return timestamped(name) if (ctx.inprogress / name).exists() else name


def is_shared_folder(folder):
  """True if `folder` holds discs in "Disc N" folders."""
  return any(
      child.is_dir() and disc_number(child) for child in folder.iterdir()
  )


def free_disc_folder(folder):
  """The first "Disc N" folder in `folder` that doesn't exist yet."""
  for number in range(1, MAX_DISCS + 1):
    disc = folder / DISC_FOLDER.format(number)
    if not disc.exists():
      return disc
  return folder.with_name(timestamped(folder.name))


def share_folder(folder):
  """Move the rip in `folder` to `folder`/Disc 1."""
  moving = folder.with_name(timestamped(folder.name))
  folder.rename(moving)
  folder.mkdir()
  moving.rename(folder / DISC_FOLDER.format(1))


def destination(ctx, name):
  """Where a finished rip named `name` goes: root/name, or a "Disc N"
  folder in it once two discs share the name."""
  dest = ctx.root / name
  if not dest.exists():
    return dest
  if not (dest.is_dir() and is_shared_folder(dest)):
    share_folder(dest)
    ctx.log(f"{dest} moved to {dest / DISC_FOLDER.format(1)}")
  return free_disc_folder(dest)


def unfinished_rip(ctx, key):
  """The name of the unfinished rip of the disc with `key`, or None."""
  if not key:
    return None
  for pattern in (f"*/{MARKER}", f"*/*/{MARKER}"):
    for marker in sorted(ctx.inprogress.glob(pattern)):
      if marker.read_text(encoding="utf-8").strip() == key:
        return marker.parent.relative_to(ctx.inprogress).as_posix()
  return None


# ---------------------------------------------------------------------------
# Video discs
# ---------------------------------------------------------------------------

def part_path(out):
  """Where `out` is built: "name.part.mkv" beside it."""
  return out.with_name(f"{out.stem}.part{out.suffix}")


def hb_encode(ctx, dev, out, args):
  """Encode `dev` to `out` with HandBrake. True on success."""
  if out.exists():
    ctx.log(f"{dev}: {out.name} already encoded")
    return True
  HANDBRAKE_LOG_DIR.mkdir(parents=True, exist_ok=True)
  hb_log = HANDBRAKE_LOG_DIR / f"{out.stem}.log"
  ctx.log(f"{dev}: encoding {out.name}, HandBrake log: {hb_log}")
  part = part_path(out)
  with open(hb_log, "a", encoding="utf-8") as log_f:
    result = ctx.runner.run(
        ["HandBrakeCLI", "-i", dev, *args, "-Z", ctx.settings.preset,
         "-o", part],
        stdout=subprocess.DEVNULL, stderr=log_f,
    )
  if result.returncode != 0:
    return False
  part.rename(out)
  return True


def title_file(ctx, work, stem, title, only):
  """`stem`.ext for a disc's `only` title, else `stem`_tNN.ext."""
  name = stem if only else f"{stem}_t{title:02d}"
  return work / f"{name}.{ctx.settings.video_format}"


def rip_video(ctx, dev, work, stem, titles):
  """Every title at least min_video_secs long, minus any Play All, as
  files named `stem`."""
  min_secs = ctx.settings.min_video_secs
  wanted = [t for t, _length in titles_to_rip(titles, min_secs)]
  if not wanted:
    ctx.log(f"{dev}: no titles of {min_secs // SECS_PER_MINUTE}+ min")
    return False
  ctx.log(f"{dev}: ripping {len(wanted)} title(s)")
  ok = True
  for title in wanted:
    out = title_file(ctx, work, stem, title, len(wanted) == 1)
    ok = hb_encode(ctx, dev, out, ["-t", title]) and ok
  return ok


# ---------------------------------------------------------------------------
# Audio CDs
# ---------------------------------------------------------------------------

def track_file(ctx, work, track):
  """Where `track`'s finished file goes."""
  use_flac = ctx.settings.audio_format == "flac" and have("flac")
  return work / f"track{track:02d}.cdda.{'flac' if use_flac else 'wav'}"


def tag_flac(path, track, meta):
  """Tag a ripped track with the CD's names and IDs."""
  album_artist = meta.name(0, "artist")
  tags = {
      "TRACKNUMBER": str(track), "ALBUM": meta.name(0, "title"),
      "ALBUMARTIST": album_artist,
      "ARTIST": meta.name(track, "artist") or album_artist,
      "TITLE": meta.name(track, "title"),
      "MUSICBRAINZ_ALBUMID": meta.mbid,
      "MUSICBRAINZ_DISCID": meta.disc_id,
  }
  audio = FLAC(path)
  for key, value in tags.items():
    if value:
      audio[key] = value
  audio.save()


def read_track(ctx, dev, track, wav):
  """Rip `track` to `wav`. False if cdparanoia or the drive failed."""
  result = ctx.runner.run(["cdparanoia", "-q", "-d", dev, track, wav])
  errors = (result.stderr or "").strip()
  if errors:
    ctx.log(f"{dev}: cdparanoia: {errors}")
  # A drive that drops off the bus can leave a bad file and exit 0.
  if any(e in errors for e in LOST_DRIVE_ERRORS):
    ctx.log(f"{dev}: lost the drive while ripping track {track}")
    return False
  return result.returncode == 0


def encode_flac(ctx, part_wav, part_flac, track, meta):
  result = ctx.runner.run([
      "flac", "-s", "-f", "--best", "--delete-input-file",
      "-o", part_flac, part_wav,
  ])
  if result.returncode != 0:
    return False
  tag_flac(part_flac, track, meta)
  return True


def rip_track(ctx, dev, work, track, sectors, meta):
  """Rip, encode and tag one track: RIPPED, UNREADABLE or FAILED."""
  out = track_file(ctx, work, track)
  part = work / f"track{track:02d}.part"
  wav = part.with_suffix(".wav")
  if not read_track(ctx, dev, track, wav):
    wav.unlink(missing_ok=True)
    return FAILED
  # cdparanoia deletes the file but exits 0 on unrecoverable errors.
  if not wav.exists() or wav.stat().st_size == 0:
    return UNREADABLE
  if wav.stat().st_size < sectors * CD_SECTOR_BYTES:
    ctx.log(f"{dev}: track {track} came out short")
    wav.unlink()
    return FAILED
  done = wav
  if out.suffix == ".flac":
    done = part.with_suffix(".flac")
    if not encode_flac(ctx, wav, done, track, meta):
      return FAILED
  done.rename(out)
  return RIPPED


def rip_audio(ctx, dev, work, _stem, meta):
  """Rip every track, skipping unreadable ones. True unless a rip
  failed or no track could be read."""
  tracks = parse_cd_tracks(ctx.output(["cdparanoia", "-Q", "-d", dev]))
  if not tracks:
    ctx.log(f"{dev}: no audio tracks found")
    return False
  skipped = []
  for i, (track, sectors) in enumerate(tracks, 1):
    progress = f"track {i}/{len(tracks)}"
    if track_file(ctx, work, track).exists():
      ctx.log(f"{dev}: {progress} already ripped")
      continue
    title = meta.name(track, "title")
    ctx.log(f"{dev}: ripping {progress}" + (f": {title}" if title else ""))
    outcome = rip_track(ctx, dev, work, track, sectors, meta)
    if outcome == FAILED:
      return False
    if outcome == UNREADABLE:
      ctx.log(f"{dev}: can't read track {track}, skipping it")
      skipped.append(f"{track} ({title})" if title else str(track))
  if skipped:
    ctx.log(f"{dev}: skipped unreadable tracks: {', '.join(skipped)}")
  return len(skipped) < len(tracks)


# ---------------------------------------------------------------------------
# Data discs
# ---------------------------------------------------------------------------

def rip_data(ctx, dev, work, stem, _details):
  """Image the disc to `stem`.iso, resuming a partial one."""
  iso = work / f"{stem}.iso"
  mib = iso.stat().st_size // MIB if iso.exists() else 0
  if mib:
    ctx.log(f"{dev}: resuming image at {mib} MiB")
  result = ctx.runner.run([
      "dd", f"if={dev}", f"of={iso}", "bs=1M", f"skip={mib}",
      f"seek={mib}", "conv=notrunc", "iflag=fullblock", "status=none",
  ])
  return result.returncode == 0


RIPPERS = {AUDIO_DISC: rip_audio, VIDEO_DISC: rip_video, DATA_DISC: rip_data}


# ---------------------------------------------------------------------------
# One disc, start to finish
# ---------------------------------------------------------------------------

def drive_present(dev):
  return Path(dev).exists()


def eject_disc(ctx, dev):
  """Eject `dev`, retrying while the drive recovers from errors."""
  if not ctx.settings.eject:
    return
  if not drive_present(dev):
    ctx.log(f"{dev}: drive disconnected, remove the disc by hand")
    return
  for _try in range(EJECT_TRIES):
    if ctx.runner.run(["eject", dev]).returncode == 0:
      return
    ctx.runner.sleep(EJECT_RETRY_SECS)
  ctx.log(f"{dev}: couldn't eject the disc, remove it by hand")


def publish(ctx, dev, work, name, kind):
  """Move a finished rip in `work` into root as `name` and run the
  post-rip command."""
  (work / MARKER).unlink(missing_ok=True)
  with ctx.publish_lock:
    (ctx.root / name).parent.mkdir(parents=True, exist_ok=True)
    dest = destination(ctx, name)
    work.rename(dest)
  if work.parent != ctx.inprogress:
    try:
      work.parent.rmdir()
    except OSError:
      pass
  ctx.log(f"{dev}: done -> {dest}")
  if not ctx.settings.post_cmd:
    return
  cmd = [*shlex.split(ctx.settings.post_cmd), dest, kind]
  try:
    failed = ctx.runner.run(cmd, stdout=None, stderr=None).returncode
  except OSError:
    failed = True
  if failed:
    ctx.log(f"{dev}: post-rip command failed")


def read_disc(ctx, dev, props):
  """(type, details): AudioMeta for a CD, else HandBrake's titles."""
  if is_audio_disc(props):
    return AUDIO_DISC, audio_meta(ctx, dev)
  titles = hb_titles(ctx, dev)
  return disc_type(props, titles), titles


def rip_names(ctx, dev, kind, details):
  """(name, work, key): the disc's name in root, the folder in
  .inprogress its rip is built in (its unfinished rip, if any), and
  its key."""
  meta = details if kind == AUDIO_DISC else None
  key = disc_key(ctx, dev, kind, meta)
  name = disc_name(ctx, dev, kind, meta)
  unfinished = unfinished_rip(ctx, key)
  if unfinished:
    ctx.log(f"{dev}: resuming unfinished rip")
  return name, ctx.inprogress / (unfinished or work_name(ctx, name)), key


def is_rip_of(work, key):
  """True if `work` holds the unfinished rip of the disc with `key`."""
  marker = work / MARKER
  if not (key and marker.is_file()):
    return False
  return marker.read_text(encoding="utf-8").strip() == key


def try_lock(lock):
  """Take the exclusive lock on fd `lock`; False if it's held."""
  try:
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
  except BlockingIOError:
    return False
  return True


def wait_for_lock(ctx, lock):
  """Take the lock on fd `lock` once its holder lets go."""
  # Deliberately unbounded: the other rip ends or the user quits.
  while not try_lock(lock):
    ctx.runner.sleep(LOCK_POLL_SECS)


def lock_work(ctx, dev, work, lock, key):
  """Lock `work`, open as fd `lock`: LOCKED, BUSY if another disc's
  rip holds it, or FINISHED if this disc's rip finished meanwhile."""
  if try_lock(lock):
    return LOCKED
  if not is_rip_of(work, key):
    ctx.log(f"{dev}: {work} is already being ripped, skipping")
    return BUSY
  # The drive dropped off the bus and came back under a new name while
  # its old rip was still running: take over once that rip ends.
  ctx.log(f"{dev}: waiting for the earlier rip of this disc to stop")
  wait_for_lock(ctx, lock)
  if is_rip_of(work, key):
    return LOCKED
  ctx.log(f"{dev}: the earlier rip of this disc finished")
  return FINISHED


def rip_work(ctx, dev, kind, details, name, work, key):
  """Rip the disc into locked `work`, eject it and publish the rip.
  True on success."""
  if key:
    (work / MARKER).write_text(key + "\n", encoding="utf-8")
  ctx.log(f"{dev}: ripping {kind} disc to {work}")
  ok = RIPPERS[kind](ctx, dev, work, Path(name).name, details)
  eject_disc(ctx, dev)
  if ok:
    publish(ctx, dev, work, name, kind)
  else:
    ctx.log(f"{dev}: rip FAILED, reinsert the disc to resume ({work})")
  return ok


def rip_disc(ctx, dev):
  """Rip the disc in `dev`, then eject it. True on success."""
  props = probe(ctx, dev)
  if not has_media(props):
    ctx.log(f"{dev}: no disc")
    return False
  kind, details = read_disc(ctx, dev, props)
  name, work, key = rip_names(ctx, dev, kind, details)
  work.mkdir(parents=True, exist_ok=True)
  lock = os.open(work, os.O_RDONLY)
  try:
    outcome = lock_work(ctx, dev, work, lock, key)
    if outcome == BUSY:
      return False
    if outcome == FINISHED:
      eject_disc(ctx, dev)
      return True
    return rip_work(ctx, dev, kind, details, name, work, key)
  finally:
    os.close(lock)
