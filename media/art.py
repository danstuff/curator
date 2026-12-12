"""Album art: `scan` downloads it to tmp/art, mirroring root; `apply`
copies it into root."""

import argparse
import io
import shutil
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

try:
  from PIL import Image
except ImportError:
  Image = None

from common.cli import DEFAULT_TMP_DIR
from common.files import iter_queued_files
from common.http import TIMEOUT, USER_AGENT
from common.ui import missing_package, report, warn

from .music import album_identity, album_track_count
from .musicbrainz import configure_musicbrainz, find_release_id

DEFAULT_ART_DIR = str(Path(DEFAULT_TMP_DIR) / "art")
ALBUM_ART_FILENAME = "album.jpg"
ALBUM_ART_SIZE = (300, 300)
COVER_ART_ARCHIVE_FRONT_URL = (
    "https://coverartarchive.org/release/{mbid}/front"
)


def fetch_cover_art(release_id):
  request = Request(
      COVER_ART_ARCHIVE_FRONT_URL.format(mbid=release_id),
      headers={"User-Agent": USER_AGENT},
  )
  with urlopen(request, timeout=TIMEOUT) as response:
    return response.read()


def image_format(filename):
  """Pillow's format for saving `filename` ("cover.png" -> "PNG"),
  or None if it can't write that extension."""
  fmt = Image.registered_extensions().get(Path(filename).suffix.lower())
  return fmt if fmt in Image.SAVE else None


def art_filename(text):
  """argparse type: a plain filename Pillow can save, e.g.
  cover.png."""
  name = text.strip()
  if not name or Path(name).name != name:
    raise argparse.ArgumentTypeError(
        f"{text!r} isn't a plain filename (e.g. cover.jpg)")
  suffix = Path(name).suffix
  if not suffix:
    raise argparse.ArgumentTypeError(
        f"{text!r} has no image extension (e.g. cover.jpg)")
  if Image is not None and image_format(name) is None:
    raise argparse.ArgumentTypeError(
        f"can't save {suffix!r} images; try .jpg or .png")
  return name


def save_album_art(image_bytes, dest_path):
  """Resize the art and save it in the format its name implies."""
  image = Image.open(io.BytesIO(image_bytes)).convert("RGB")
  image = image.resize(ALBUM_ART_SIZE, Image.LANCZOS)
  image.save(dest_path, image_format(dest_path.name))


def download_album_art(artist_name, album_name, dest_dir, filename,
                       track_count=None):
  """Save an album's cover art as dest_dir/filename. Errors are
  warned about, never raised."""
  dest_dir.mkdir(parents=True, exist_ok=True)
  art_path = dest_dir / filename
  album_key = f"{artist_name}/{album_name}"
  try:
    release_id = find_release_id(artist_name, album_name, track_count)
  except Exception as exc:
    warn(f"MusicBrainz release search failed for {album_key}: {exc}")
    return
  if not release_id:
    warn(f"No MusicBrainz release found for album art: {album_key}")
    return
  try:
    save_album_art(fetch_cover_art(release_id), art_path)
  except (URLError, OSError) as exc:
    if isinstance(exc, HTTPError) and exc.code == 404:
      warn(f"No cover art available for {album_key}")
    else:
      warn(f"Cover art download failed for {album_key}: {exc}")
    return
  print(f"Album art: {art_path}")


def album_art_available(contact):
  """True if album art can be downloaded; notes why not otherwise."""
  if not configure_musicbrainz(contact):
    missing_package(
        "musicbrainzngs", "musicbrainzngs", "can't download album art.",
    )
    return False
  if Image is None:
    missing_package("Pillow", "pillow", "can't download album art.")
    return False
  return True


def queue_album_art(root, art_dir, filename, contact, album_dirs):
  """Download cover art to art_dir, mirroring root, for each of
  `album_dirs` (folders under root) without a `filename` of its
  own."""
  if not album_art_available(contact):
    return
  root = Path(root).absolute()
  for album_dir in album_dirs:
    album_dir = Path(album_dir).absolute()
    if (album_dir / filename).exists():
      continue
    album_name, _offset = album_identity(album_dir)
    dest_dir = Path(art_dir) / album_dir.relative_to(root)
    download_album_art(album_dir.parent.name, album_name, dest_dir,
                       filename, album_track_count(album_dir))


def apply_album_art(root, art_dir, dry_run=False):
  """Copy queued art into matching albums, never replacing existing
  art. Returns the number of files copied."""
  copied = 0
  for art, dest_dir in iter_queued_files(art_dir, root):
    dest = dest_dir / art.name
    if dest.exists():
      print(f"Keeping existing album art: {dest}")
      continue
    if not dry_run:
      shutil.copyfile(art, dest)
    report("copy", dest, dry_run)
    copied += 1
  return copied
