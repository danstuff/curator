"""The YAML changes queue: scan writes it, check edits it, apply
reads it."""

import os
import re
import sys
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from .files import IGNORE_FILENAME, is_ignored, load_ignore_spec
from .ui import outcome, report, warn, warn_missing_file

ROOT_HEADER_RE = re.compile(r"^#\s*root:\s*(.+?)\s*$")

# Queue field naming what each entry's file is.
TYPE_KEY = "type"
# A folder scan found already correct, with its type, e.g.
# "# unchanged: Music/Eagles/Hotel California (song)".
UNCHANGED_PREFIX = "# unchanged: "
UNCHANGED_RE = re.compile(
    rf"^{re.escape(UNCHANGED_PREFIX)}(.+) \((\w+)\)$")

QUEUE_HEADER = """\
# Media metadata changes queue.
#
# Review and edit the fields below as needed, then apply with:
#   {script} apply {root} {queue}
#
# Delete a field to skip just that change, or remove a whole file's entry
# to skip that file entirely. File paths (relative to root) are the keys.
# A "# was: ..." comment shows the field's previous value, where it had one.
# The "type" line (song, episode or movie) is read by check and apply.
# "# unchanged:" lines list folders already correct; rerunning an
# interrupted scan skips them and every file already queued.

"""


def render_yaml_scalar(value):
  """`value` as a single-line flow-style YAML scalar."""
  dumped = yaml.safe_dump(
      value, default_flow_style=True, allow_unicode=True,
      width=float("inf"),
  )
  return dumped.split("\n", 1)[0]


def load_queue(queue_file):
  with open(queue_file, encoding="utf-8") as f:
    return yaml.safe_load(f) or {}


def blank_to_none(value):
  """None for "" or [] (but not 0)."""
  return None if value in ("", []) else value


def scan_fields(keys, args):
  """`keys`, cut down to the `--fields` list, if one were given."""
  if not args.fields:
    return keys
  return tuple(k for k in keys if k in args.fields)


def restrict_updates(updates, keys):
  """`updates` without keys outside `keys`."""
  return {k: v for k, v in updates.items() if k in keys}


def build_queue_fields(current, updates, keys, coerce=None):
  """(fields, previous): `fields` has every key in `keys`, from
  `updates` else `current`; `previous` has old values of updated
  keys. `coerce(key, value)` may convert non-None values."""
  fields, previous = {}, {}
  for key in keys:
    if key in updates:
      value = updates[key]
      previous[key] = current.get(key)
    else:
      value = blank_to_none(current.get(key))
    if coerce and value is not None:
      value = coerce(key, value)
    fields[key] = value
  return fields, previous


def write_queue_header(queue_f, args):
  queue_f.write(f"# root: {Path(args.root).resolve()}\n")
  queue_f.write(QUEUE_HEADER.format(
      script=sys.argv[0], root=args.root, queue=args.queue,
  ))
  queue_f.flush()


def field_lines(fields, previous=None):
  """Queue lines for `fields`, with "# was:" comments from
  `previous`."""
  lines = []
  for key, value in fields.items():
    line = f"  {key}: {render_yaml_scalar(value)}"
    if previous and previous.get(key):
      line += f"  # was: {render_yaml_scalar(previous[key])}"
    lines.append(line)
  return lines


def entry_text(file, fields, previous):
  """One queue entry's lines."""
  lines = [f"{render_yaml_scalar(file)}:", *field_lines(fields, previous)]
  return "\n".join(lines) + "\n"


def append_to_queue(queue_f, text):
  """Append `text` in one write, fsynced, so an interrupted scan
  leaves only whole groups."""
  queue_f.write(text)
  queue_f.flush()
  os.fsync(queue_f.fileno())


def compute_entry(compute, path):
  """`compute(path)`, or None (after a warning) if it raised."""
  try:
    return compute(path)
  except Exception as exc:
    warn(f"Unexpected error on {path}: {exc}")
    return None


def flush_group(queue_f, entries, counts, write_all=False):
  """Queue every entry of a group if any changed (or `write_all`),
  else report each OK. `entries` is a list of (file, fields, previous,
  changed), or None for a file that couldn't be scanned. Returns the
  files reported OK."""
  scanned = [entry for entry in entries if entry is not None]
  if len(scanned) < len(entries):
    counts["error"] += len(entries) - len(scanned)
  write_all = write_all or any(changed for *_rest, changed in scanned)
  ok_files, text = [], ""
  for file, fields, previous, changed in scanned:
    counts["queued" if changed else "ok"] += 1
    if write_all:
      counts["written"] += 1
      text += entry_text(file, fields, previous)
    else:
      print(f"{file}: OK")
      ok_files.append(file)
  if text:
    print(text, end="")
    append_to_queue(queue_f, text)
  return ok_files


@dataclass(frozen=True)
class FolderDone:
  """Follows a folder's last scan group: `folder` (relative to root)
  is finished, and its entries are of type `kind`."""
  folder: str
  kind: str


def scan_to_queue(args, items, write_all=False, resume=False):
  """Write `items` to args.queue: groups, each a list of entries (see
  flush_group) queued whole if any entry in it changed, and
  FolderDones, marking finished folders with OK files "# unchanged".
  `write_all` queues every entry; `resume` appends to the queue."""
  counts = Counter()
  queue_path = Path(args.queue)
  queue_path.parent.mkdir(parents=True, exist_ok=True)
  with open(queue_path, "a" if resume else "w", encoding="utf-8") as queue_f:
    if not resume:
      write_queue_header(queue_f, args)
    ok_folders = set()
    for item in items:
      if not isinstance(item, FolderDone):
        ok_files = flush_group(queue_f, item, counts, write_all)
        ok_folders.update(str(Path(f).parent) for f in ok_files)
      elif item.folder in ok_folders:
        ok_folders.discard(item.folder)
        append_to_queue(
            queue_f, f"{UNCHANGED_PREFIX}{item.folder} ({item.kind})\n",
        )
  return counts


@dataclass
class ScanProgress:
  """What an earlier scan wrote to the queue: {file: type} of its
  entries and {folder: type} of its "# unchanged" folders."""
  entries: dict = field(default_factory=dict)
  folders: dict = field(default_factory=dict)

  def folder_kind(self, folder, files):
    """The type of `folder` (relative to root) holding `files`, if an
    earlier scan finished it, else None."""
    if folder in self.folders:
      return self.folders[folder]
    kinds = {self.entries.get(file) for file in files}
    if len(kinds) != 1 or None in kinds:
      return None
    return kinds.pop()

  def unqueued(self, entries):
    """`entries` (see flush_group) not already in the queue."""
    return [e for e in entries if e is None or e[0] not in self.entries]


def cant_resume(queue_file, reason):
  sys.exit(f"Error: can't resume from {queue_file}: {reason}. Fix or "
           f"delete it to start over.")


def load_progress(queue_file):
  """The ScanProgress recorded in `queue_file`, or None if there's no
  queue to resume. Exits if it can't be read."""
  path = Path(queue_file)
  if not path.exists():
    return None
  text = path.read_text(encoding="utf-8")
  try:
    entries = yaml.safe_load(text) or {}
  except yaml.YAMLError as exc:
    cant_resume(queue_file, f"invalid YAML ({exc})")
  if not isinstance(entries, dict):
    cant_resume(queue_file, "not a queue")
  progress = ScanProgress({
      str(file): fields.get(TYPE_KEY) if isinstance(fields, dict) else None
      for file, fields in entries.items()
  })
  for line in text.splitlines():
    match = UNCHANGED_RE.match(line)
    if match:
      progress.folders[match[1]] = match[2]
  return progress


def print_scan_summary(counts, args):
  if counts["written"] or counts["resumed"]:
    script = sys.argv[0]
    earlier = (f", after {counts['resumed']} from the earlier scan"
               if counts["resumed"] else "")
    print(f"\n{counts['written']} entries ({counts['queued']} with "
          f"pending changes) written to {args.queue}{earlier}")
    print(
        "Review it, then optionally:\n"
        f"  {script} check {args.queue}\n"
        "then apply with:\n"
        f"  {script} apply {args.root} {args.queue}"
    )
  else:
    print("\nNo changes needed.")
  print(f"({counts['ok']} already correct, {counts['error']} errors)")


def read_root_header(queue_file):
  """The root `scan` stamped on `queue_file`, or None."""
  with open(queue_file, encoding="utf-8") as f:
    match = ROOT_HEADER_RE.match(f.readline())
  return match.group(1) if match else None


def verify_queue_root(queue_file, root):
  """Exit if `queue_file` was scanned from a different root."""
  stored_root = read_root_header(queue_file)
  if stored_root is None:
    warn(f"{queue_file} has no recorded root -- skipping root check.")
    return
  resolved_root = str(Path(root).resolve())
  if stored_root != resolved_root:
    print(
        f"Error: {queue_file} was scanned for root {stored_root!r}, "
        f"not {resolved_root!r}.",
        file=sys.stderr,
    )
    sys.exit(1)


def preview_fields(path, fields):
  """Print the non-null `fields` a dry-run apply would write."""
  report("apply", path, dry_run=True)
  set_fields = {
      k: v for k, v in fields.items() if v is not None and k != TYPE_KEY
  }
  print("\n".join(field_lines(set_fields)))


def apply_one_file(root, spec, file, fields, write_fields, dry_run):
  """`write_fields(path, fields)` for one entry, unless `dry_run`.
  Returns "applied", "ignored" or "error"."""
  path = root / file
  if is_ignored(spec, root, path):
    warn(f"Ignored by {IGNORE_FILENAME}, skipping: {path}")
    return "ignored"
  if not path.exists():
    warn_missing_file(path)
    return "error"
  if dry_run:
    preview_fields(path, fields)
    return "applied"
  try:
    write_fields(path, fields)
  except Exception as exc:
    warn(f"Failed to apply changes to {path}: {exc}")
    return "error"
  report("apply", path, dry_run)
  return "applied"


def apply_queue(root, queue_file, write_fields, dry_run=False):
  """Apply every entry of `queue_file` via `write_fields`."""
  root = Path(root)
  spec = load_ignore_spec(root)
  counts = Counter()
  for file, fields in load_queue(queue_file).items():
    counts[apply_one_file(
        root, spec, file, fields, write_fields, dry_run,
    )] += 1
  print(
      f"\n{counts['applied']} {outcome('apply', dry_run)}, "
      f"{counts['error']} errors, {counts['ignored']} ignored."
  )
  return counts
