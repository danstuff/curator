"""The `apply` step: write the queue, album art and subtitles."""

from pathlib import Path

from common.queue import apply_queue, verify_queue_root
from common.ui import outcome

from .art import ART_DIR, apply_album_art
from .kinds import is_audio
from .music import write_song_fields
from .subtitles import SUBTITLES_DIR, apply_subtitles
from .video import write_tags


def write_entry(path, fields):
  """Write a queue entry's `fields` to `path`'s tags."""
  if is_audio(path):
    write_song_fields(path, fields)
  else:
    write_tags(path, fields)


def run_apply(args):
  root = Path(args.root)
  verify_queue_root(args.queue, root)
  apply_queue(root, args.queue, write_entry, args.dry_run)
  copied = apply_album_art(root, ART_DIR, args.dry_run)
  if copied:
    print(f"{copied} album art file(s) {outcome('copy', args.dry_run)}.")
  added = apply_subtitles(root, SUBTITLES_DIR, args.dry_run)
  if added:
    print(f"{added} video(s) {outcome('subtitle', args.dry_run)}.")
