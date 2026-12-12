"""Dry runs, apply's safety checks, scan errors and ffmpeg failures."""

from argparse import Namespace

import pytest

from common.ffmpeg import run_ffmpeg
from common.files import move
from common.queue import apply_queue, compute_entry, scan_to_queue
from common.steps import process_each
from common.ui import past_tense
from conftest import needs_ffmpeg, write_queue


def make_library(root):
  for rel in ("A/B/1.mkv", "A/B/2.mkv", "Skip/x.mkv", "A/B/junk.tmp"):
    (root / rel).parent.mkdir(parents=True, exist_ok=True)
    (root / rel).write_text(rel)
  (root / ".curatorignore").write_text("Skip/\n*.tmp\n")
  return root


def test_past_tense():
  assert [past_tense(v) for v in ("convert", "normalize", "apply")] == \
      ["converted", "normalized", "applied"]


def test_process_each(tmp_path, capsys):
  paths = [tmp_path / "a", tmp_path / "b"]
  done = []

  def perform(path):
    if path.name == "b":
      raise RuntimeError("boom")
    done.append(path.name)

  counts = process_each(paths, lambda p: p.name, perform, "convert",
                        "file")
  assert done == ["a"]
  assert (counts["done"], counts["error"]) == (1, 1)
  out, err = capsys.readouterr()
  assert "Converted: a" in out
  assert "1 file(s) converted, 1 error(s)." in out
  assert "Failed to convert" in err


def test_process_each_dry_run(tmp_path, capsys):
  def perform(_path):
    raise AssertionError("dry run performed work")

  process_each([tmp_path / "a"], lambda p: p.name, perform, "convert",
               "file", dry_run=True)
  out = capsys.readouterr().out
  assert "Would convert: a" in out
  assert "1 file(s) would be converted, 0 error(s)." in out


def test_move_dry_run(tmp_path, capsys):
  path = tmp_path / "old.mkv"
  path.touch()
  move(path, tmp_path / "new.mkv", dry_run=True)
  assert path.exists()
  assert "Would rename: old.mkv -> new.mkv" in capsys.readouterr().out
  move(path, tmp_path / "new.mkv")
  assert (tmp_path / "new.mkv").exists() and not path.exists()


def test_apply_queue_skips_ignored_missing_and_failures(tmp_path, capsys):
  root = make_library(tmp_path / "lib")
  queue = write_queue(tmp_path / "q.yml", (
      "A/B/1.mkv: {title: One}\n"
      "A/B/2.mkv: {title: Boom}\n"
      "Skip/x.mkv: {title: X}\n"
      "A/B/gone.mkv: {title: Gone}\n"
  ))
  written = []

  def write_fields(path, fields):
    if fields["title"] == "Boom":
      raise RuntimeError("disk on fire")
    written.append((path.relative_to(root).as_posix(), fields))

  counts = apply_queue(root, queue, write_fields)
  assert written == [("A/B/1.mkv", {"title": "One"})]
  assert (counts["applied"], counts["ignored"], counts["error"]) == \
      (1, 1, 2)
  err = capsys.readouterr().err
  assert "Ignored by .curatorignore, skipping" in err
  assert "File not found" in err
  assert "disk on fire" in err


def test_apply_queue_dry_run(tmp_path, capsys):
  root = make_library(tmp_path / "lib")
  queue = write_queue(tmp_path / "q.yml",
                      "A/B/1.mkv: {title: One, year: null}\n")

  def write_fields(_path, _fields):
    raise AssertionError("dry run wrote")

  counts = apply_queue(root, queue, write_fields, dry_run=True)
  assert counts["applied"] == 1
  out = capsys.readouterr().out
  assert f"Would apply: {root / 'A/B/1.mkv'}\n  title: One\n" in out
  assert "year" not in out
  assert "1 would be applied" in out


def queue_body(path):
  return path.read_text().split("\n\n", 1)[1]


def entry(file, changed=False):
  return file, {"title": file}, {}, changed


def test_scan_to_queue_outcomes(tmp_path, capsys):
  queue = tmp_path / "q.yml"
  args = Namespace(root=str(tmp_path), queue=str(queue))
  groups = [[None], [entry("y")], [entry("z", changed=True)]]
  counts = scan_to_queue(args, groups)
  assert counts == {"error": 1, "ok": 1, "queued": 1, "written": 1}
  assert "y: OK" in capsys.readouterr().out
  assert queue_body(queue) == "z:\n  title: z\n"


def test_scan_to_queue_writes_whole_changed_groups(tmp_path):
  queue = tmp_path / "q.yml"
  args = Namespace(root=str(tmp_path), queue=str(queue))
  groups = [
      [entry("A/1"), entry("A/2", changed=True), entry("A/3")],
      [entry("B/1"), entry("B/2")],
  ]
  counts = scan_to_queue(args, groups)
  assert counts == {"queued": 1, "ok": 4, "written": 3}
  assert queue_body(queue) == (
      "A/1:\n  title: A/1\nA/2:\n  title: A/2\nA/3:\n  title: A/3\n"
  )


def test_scan_to_queue_write_all_queues_unchanged(tmp_path):
  queue = tmp_path / "q.yml"
  args = Namespace(root=str(tmp_path), queue=str(queue))
  counts = scan_to_queue(args, [[entry("a"), entry("b")]], write_all=True)
  assert counts == {"ok": 2, "written": 2}
  assert queue_body(queue) == "a:\n  title: a\nb:\n  title: b\n"


def test_compute_entry_warns_on_error(capsys):
  def compute(path):
    raise ValueError("bad tags")

  assert compute_entry(compute, "x.mkv") is None
  assert "Unexpected error on x.mkv: bad tags" in capsys.readouterr().err


@needs_ffmpeg
def test_run_ffmpeg_failure_removes_partial_output(tmp_path):
  tmp_out = tmp_path / ".partial.mkv"
  tmp_out.write_text("half-written")
  cmd = ["ffmpeg", "-loglevel", "error", "-i",
         str(tmp_path / "missing.mkv"), str(tmp_out)]
  with pytest.raises(RuntimeError, match="ffmpeg failed"):
    run_ffmpeg(cmd, tmp_out)
  assert not tmp_out.exists()
