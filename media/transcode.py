"""The `convert` and `normalize` steps: re-encode audio or remux video
with ffmpeg, keeping tags."""

from pathlib import Path

from common.ffmpeg import require_ffmpeg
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


def run_normalize(args):
  """Normalize every track's loudness with ffmpeg's loudnorm."""
  if not require_ffmpeg("normalize loudness"):
    return
  filter_arg = (
      f"loudnorm=I={args.lufs}:TP={TRUE_PEAK}:LRA={LOUDNESS_RANGE}"
  )
  root = Path(args.root)
  subfolder = resolve_subfolder(root, args.subfolder)
  process_each(
      iter_media_files(root, subfolder, is_audio), str,
      lambda path: reencode(path, filter_arg=filter_arg),
      "normalize", "track", args.dry_run,
  )
