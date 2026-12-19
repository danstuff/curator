"""The `convert` and `normalize` steps: re-encode audio or remux video
with ffmpeg, keeping tags."""

import json
import math
import subprocess
from pathlib import Path

from common.ffmpeg import audio_sample_rate, require_ffmpeg
from common.files import resolve_subfolder, with_extension
from common.steps import convert_extensions, process_each
from common.ui import warn

from .kinds import AUDIO_EXTENSIONS, VIDEO_EXTENSIONS, is_audio
from .library import iter_media_files
from .music import reencode
from .subtitles import SUBTITLE_CODECS
from .video import read_tags, remux, write_tags

DEFAULT_LUFS = -16.0
# loudnorm's true peak (dBTP) and loudness range (LU) targets.
TRUE_PEAK = -1.5
LOUDNESS_RANGE = 11
# loudnorm's second-pass options, from its first pass's JSON keys.
MEASURED_OPTIONS = {
    "measured_I": "input_i", "measured_TP": "input_tp",
    "measured_LRA": "input_lra", "measured_thresh": "input_thresh",
    "offset": "target_offset",
}


def remux_video(path, to_ext):
  """Remux `path` into `to_ext`, keeping streams and tags."""
  tags = read_tags(path)
  codec = SUBTITLE_CODECS.get(to_ext)
  args = ["-c:s", codec] if codec else ["-sn"]
  new_path = remux(path, args, new_suffix=to_ext)
  write_tags(new_path, tags)
  return new_path


def convert_file(path, to_ext):
  """Re-encode audio, or remux video, into `to_ext`."""
  if is_audio(path):
    return reencode(path, new_suffix=to_ext)
  return remux_video(path, to_ext)


def same_media(from_ext, to_ext):
  """True if both extensions are audio, or both video."""
  return any(
      from_ext in exts and to_ext in exts
      for exts in (AUDIO_EXTENSIONS, VIDEO_EXTENSIONS)
  )


def run_convert(args):
  """Convert every `from` file under root to `to`."""
  if not require_ffmpeg("convert"):
    return
  exts = convert_extensions(args)
  if exts is None:
    return
  from_ext, to_ext = exts
  if not same_media(from_ext, to_ext):
    warn(f"{from_ext} and {to_ext} aren't both audio or both video "
         f"extensions -- nothing to do.")
    return
  root = Path(args.root)
  subfolder = resolve_subfolder(root, args.subfolder)
  process_each(
      with_extension(iter_media_files(root, subfolder), from_ext),
      lambda path: f"{path.name} -> {path.with_suffix(to_ext).name}",
      lambda path: convert_file(path, to_ext),
      "convert", "file", args.dry_run,
  )


def loudnorm_targets(lufs):
  return f"I={lufs}:TP={TRUE_PEAK}:LRA={LOUDNESS_RANGE}"


def parse_loudnorm_json(stderr):
  """The measurements loudnorm's print_format=json leaves at the end
  of ffmpeg's `stderr`."""
  start, end = stderr.rfind("{"), stderr.rfind("}")
  if start < 0 or end < start:
    raise RuntimeError("loudnorm printed no measurements")
  return json.loads(stderr[start:end + 1])


def measure_loudness(path, lufs):
  """loudnorm's first pass over `path`: its measurements, as a dict."""
  cmd = [
      "ffmpeg", "-hide_banner", "-nostats", "-i", str(path),
      "-af", f"loudnorm={loudnorm_targets(lufs)}:print_format=json",
      "-f", "null", "-",
  ]
  result = subprocess.run(cmd, capture_output=True, text=True)
  if result.returncode != 0:
    lines = result.stderr.strip().splitlines()
    raise RuntimeError(
        f"ffmpeg failed: {lines[-1] if lines else 'unknown'}")
  return parse_loudnorm_json(result.stderr)


def loudnorm_filter(lufs, measured):
  """loudnorm's second pass: one linear gain from the first pass's
  `measured` values. (loudnorm still goes dynamic where that gain
  would push peaks past TRUE_PEAK.)"""
  values = {
      option: measured[key] for option, key in MEASURED_OPTIONS.items()
  }
  if not all(math.isfinite(float(v)) for v in values.values()):
    raise RuntimeError("too short or quiet to measure its loudness")
  options = ":".join(f"{option}={v}" for option, v in values.items())
  return f"loudnorm={loudnorm_targets(lufs)}:{options}:linear=true"


def normalize_song(path, lufs):
  """Bring `path` to `lufs` in two loudnorm passes. loudnorm outputs
  192 kHz, so the song is resampled back to its own rate."""
  measured = measure_loudness(path, lufs)
  filter_arg = (
      f"{loudnorm_filter(lufs, measured)},"
      f"aresample={audio_sample_rate(path)}"
  )
  reencode(path, filter_arg=filter_arg)


def run_normalize(args):
  """Normalize every song's loudness with two-pass ffmpeg loudnorm."""
  if not require_ffmpeg("normalize loudness"):
    return
  root = Path(args.root)
  subfolder = resolve_subfolder(root, args.subfolder)
  process_each(
      iter_media_files(root, subfolder, is_audio), str,
      lambda path: normalize_song(path, args.lufs),
      "normalize", "song", args.dry_run,
  )
