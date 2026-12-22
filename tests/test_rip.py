"""The rip step: disc parsing, ripping each disc type with faked
commands, resuming, and listening for discs."""

import os
import subprocess
import threading
import time
from pathlib import Path

import pytest

from media import disc, rip, ripper
from media.disc import AudioMeta

PROPS_AUDIO = "ID_CDROM=1\nID_CDROM_MEDIA=1\n" \
    "ID_CDROM_MEDIA_TRACK_COUNT_AUDIO=2\n"
PROPS_DVD = "ID_CDROM=1\nID_CDROM_MEDIA=1\n"
PROPS_EMPTY = "ID_CDROM=1\n"
CD_INFO = """\
CD-ROM Track List (1 - 2)
  #: MSF       LSN    Type   Green? Copy? Channels Premphasis?
  1: 00:02:00  000000 audio  false  no    2        no
  2: 03:40:03  016503 audio  false  no    2        no
170: 07:00:00  031350 leadout (70 MB raw, 70 MB formatted)
CD-TEXT for Disc:
\tTITLE: Album Name
\tPERFORMER: The Band
CD-TEXT for Track  1:
\tTITLE: First Song
"""
CD_TRACKS = """\
Table of contents (audio tracks only):
track        length               begin        copy pre ch
===========================================================
  1.       10 [00:00.10]        0 [00:00.00]    no   no  2
  2.       20 [00:00.20]       10 [00:00.10]    no   no  2
TOTAL      30 [00:00.30]    (audio only)
"""


def hb_scan(*lengths):
  """HandBrakeCLI --scan output with titles of `lengths` seconds."""
  lines = []
  for title, secs in enumerate(lengths, 1):
    lines += [f"+ title {title}:", "  + stream: /VIDEO_TS/x.VOB",
              f"  + duration: {secs // 3600:02}:{secs // 60 % 60:02}:"
              f"{secs % 60:02}"]
  return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# Parsing (pure)
# ---------------------------------------------------------------------------

def test_parse_cd_info():
  assert disc.parse_cd_toc(CD_INFO) == (1, 2, 31500, [150, 16653])
  assert disc.parse_cdtext(CD_INFO) == {
      0: {"title": "Album Name", "artist": "The Band"},
      1: {"title": "First Song"},
  }


def test_toc_ends_audio_before_enhanced_cd_data_track():
  info = CD_INFO.replace("170: 07:00:00  031350 leadout",
                         "  3: 07:00:00  031350 data")
  assert disc.parse_cd_toc(info)[2] == 31500 - 11400


def test_musicbrainz_disc_id_matches_autorip():
  assert disc.musicbrainz_disc_id((1, 3, 90000, [150, 30000, 60000])) \
      == "5o.WO.mFXLLX2zLeFlXx721PcFo-"


def test_parse_cd_tracks_and_titles():
  assert disc.parse_cd_tracks(CD_TRACKS) == [(1, 10), (2, 20)]
  assert disc.parse_hb_titles(hb_scan(5400, 75)) == [(1, 5400), (2, 75)]


@pytest.mark.parametrize("name, expected", [
    ("AC/DC: Live?", "AC_DC_ Live"), ("  ..", "disc"), (None, "disc"),
    ("x" * 100, "x" * 80),
])
def test_safe_name(name, expected):
  assert disc.safe_name(name, "disc") == expected


@pytest.mark.parametrize("titles, expected", [
    ([(1, 6000), (2, 120)], [(1, 6000)]),
    ([(1, 1300), (2, 1350), (3, 30)], [(1, 1300), (2, 1350)]),
    ([(1, 1300), (2, 1350), (3, 2650)], [(1, 1300), (2, 1350)]),
    ([(1, 1300), (2, 1350), (3, 7000)], [(1, 1300), (2, 1350), (3, 7000)]),
    ([(1, 4000), (2, 4100), (3, 8100)], [(1, 4000), (2, 4100)]),
    ([(1, 480), (2, 479)], [(1, 480)]),
    ([], []),
])
def test_titles_to_rip(titles, expected):
  assert disc.titles_to_rip(titles, 480) == expected


def test_release_names_picks_the_disc_medium():
  release = {
      "id": "r1", "title": "Album", "artist-credit-phrase": "Band",
      "medium-list": [
          {"track-count": 2, "disc-list": [{"id": "other"}],
           "track-list": [{"position": "1", "title": "Wrong"}]},
          {"track-count": 2, "disc-list": [{"id": "mine"}],
           "track-list": [
               {"position": "1", "recording": {"title": "One"}},
               {"position": "2", "title": "Two",
                "artist-credit-phrase": "Band feat. X"},
           ]},
      ],
  }
  assert disc.release_names(release, "mine", 2) == {
      0: {"title": "Album", "artist": "Band"},
      1: {"title": "One", "artist": None},
      2: {"title": "Two", "artist": "Band feat. X"},
  }


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------

def test_settings_from_env(monkeypatch):
  settings = ripper.settings_from_env("CONTACT")
  assert (settings.preset, settings.video_format, settings.audio_format,
          settings.eject) == ("Fast 720p30", "mkv", "flac", True)
  monkeypatch.setenv("CURATOR_RIP_EJECT", "No")
  monkeypatch.setenv("CURATOR_RIP_VIDEO_FORMAT", ".mp4")
  settings = ripper.settings_from_env("CONTACT")
  assert (settings.eject, settings.video_format) == (False, "mp4")
  monkeypatch.setenv("CURATOR_RIP_AUDIO_FORMAT", "mp3")
  with pytest.raises(SystemExit, match="flac, wav"):
    ripper.settings_from_env("CONTACT")


def test_min_video_length_env(monkeypatch):
  assert ripper.settings_from_env("CONTACT").min_video_secs == 480
  monkeypatch.setenv("CURATOR_MIN_VIDEO_LENGTH", " 20 ")
  assert ripper.settings_from_env("CONTACT").min_video_secs == 1200
  monkeypatch.setenv("CURATOR_MIN_VIDEO_LENGTH", "-1")
  with pytest.raises(SystemExit, match="whole number of minutes"):
    ripper.settings_from_env("CONTACT")


# ---------------------------------------------------------------------------
# Ripping with faked commands
# ---------------------------------------------------------------------------

def arg_after(cmd, flag):
  return cmd[cmd.index(flag) + 1]


class FakeDrive:
  """Fake disc tools: each command name maps to a handler returning
  (returncode, stdout, stderr)."""

  def __init__(self, props, scan="", label="MY_DISC", bad_tracks=(),
               failing_tracks=()):
    self.props, self.scan, self.label = props, scan, label
    self.bad_tracks, self.failing_tracks = bad_tracks, failing_tracks
    self.calls = []
    self.stopping = threading.Event()

  def handle(self, cmd):
    name = Path(cmd[0]).name
    if name == "cdrom_id":
      return 0, self.props, ""
    if name == "cd-info":
      return 0, CD_INFO, ""
    if name == "blkid":
      return 0, f"{self.label}\n", ""
    if name == "cdparanoia":
      return self.cdparanoia(cmd)
    if name == "HandBrakeCLI":
      if "--scan" in cmd:
        return 0, "", self.scan
      Path(arg_after(cmd, "-o")).write_bytes(b"video")
      return 0, "", ""
    if name == "dd":
      Path(cmd[2][len("of="):]).write_bytes(b"iso")
      return 0, "", ""
    return 0, "", ""

  def cdparanoia(self, cmd):
    if "-Q" in cmd:
      return 0, "", CD_TRACKS
    track, wav = int(cmd[4]), Path(cmd[5])
    if track in self.failing_tracks:
      return 1, "", "read error"
    if track not in self.bad_tracks:
      sectors = dict(disc.parse_cd_tracks(CD_TRACKS))[track]
      wav.write_bytes(b"\0" * sectors * ripper.CD_SECTOR_BYTES)
    return 0, "", ""

  def run(self, cmd, stdout=None, stderr=None):
    cmd = [str(part) for part in cmd]
    self.calls.append(cmd)
    code, out, err = self.handle(cmd)
    return subprocess.CompletedProcess(cmd, code, out, err)

  def sleep(self, secs):
    pass

  def commands(self, name):
    return [c for c in self.calls if Path(c[0]).name == name]


@pytest.fixture
def make_ctx(tmp_path, monkeypatch):
  """make_ctx(drive, **settings): a RipContext ripping into tmp/lib
  through `drive`'s fake commands."""
  monkeypatch.setattr(ripper, "cdrom_id_command", lambda: "cdrom_id")
  monkeypatch.setattr(ripper, "have", lambda tool: tool != "flac")
  monkeypatch.setattr(ripper, "drive_present", lambda dev: True)

  def make(drive, **settings):
    return ripper.RipContext(
        tmp_path / "lib", ripper.RipSettings(**settings), drive,
        ripper.RipLog(tmp_path / "rip.log"),
    )
  return make


def files_under(folder):
  return sorted(p.relative_to(folder).as_posix()
                for p in folder.rglob("*") if p.is_file())


def test_rip_audio_cd(make_ctx):
  drive = FakeDrive(PROPS_AUDIO)
  ctx = make_ctx(drive)
  assert ripper.rip_disc(ctx, "/dev/sr0")
  assert files_under(ctx.root) == [
      "The Band/Album Name/track01.cdda.wav",
      "The Band/Album Name/track02.cdda.wav",
  ]
  assert not list(ctx.inprogress.iterdir())
  assert drive.commands("eject") == [["eject", "/dev/sr0"]]
  assert "done ->" in ctx.log.path.read_text()


def test_audio_cd_resumes_after_failure(make_ctx):
  ctx = make_ctx(FakeDrive(PROPS_AUDIO, failing_tracks=(2,)))
  assert not ripper.rip_disc(ctx, "/dev/sr0")
  work = ctx.inprogress / "The Band" / "Album Name"
  assert files_under(work) == [".curator-rip", "track01.cdda.wav"]
  drive = FakeDrive(PROPS_AUDIO)
  ctx.runner = drive
  assert ripper.rip_disc(ctx, "/dev/sr0")
  ripped = [c[4] for c in drive.commands("cdparanoia") if "-q" in c]
  assert ripped == ["2"]
  assert "track 1/2 already ripped" in ctx.log.path.read_text()
  assert (ctx.root / "The Band" / "Album Name" / "track02.cdda.wav").exists()


def held_lock(folder):
  """An fd holding `folder`'s rip lock, as a running rip would."""
  lock = os.open(folder, os.O_RDONLY)
  assert ripper.try_lock(lock)
  return lock


def failed_audio_rip(make_ctx):
  """A context whose CD rip failed at track 2, and its work folder."""
  ctx = make_ctx(FakeDrive(PROPS_AUDIO, failing_tracks=(2,)))
  assert not ripper.rip_disc(ctx, "/dev/sr0")
  return ctx, ctx.inprogress / "The Band" / "Album Name"


def test_reconnected_drive_resumes_once_old_rip_stops(make_ctx):
  ctx, work = failed_audio_rip(make_ctx)
  lock = held_lock(work)
  drive = FakeDrive(PROPS_AUDIO)
  drive.sleep = lambda secs: os.close(lock)
  ctx.runner = drive
  assert ripper.rip_disc(ctx, "/dev/sr1")
  ripped = [c[4] for c in drive.commands("cdparanoia") if "-q" in c]
  assert ripped == ["2"]
  assert "waiting for the earlier rip" in ctx.log.path.read_text()
  assert (ctx.root / "The Band" / "Album Name" / "track02.cdda.wav").exists()


def test_reconnected_drive_skips_disc_finished_meanwhile(make_ctx):
  ctx, work = failed_audio_rip(make_ctx)
  lock = held_lock(work)
  published = ctx.root / "Published"

  def publish(secs):
    (work / ripper.MARKER).unlink()
    work.rename(published)
    os.close(lock)

  drive = FakeDrive(PROPS_AUDIO)
  drive.sleep = publish
  ctx.runner = drive
  assert ripper.rip_disc(ctx, "/dev/sr1")
  assert not [c for c in drive.commands("cdparanoia") if "-q" in c]
  assert drive.commands("eject") == [["eject", "/dev/sr1"]]
  assert files_under(published) == ["track01.cdda.wav"]


def test_folder_locked_by_another_disc_is_skipped(make_ctx):
  ctx, work = failed_audio_rip(make_ctx)
  lock, other = held_lock(work), os.open(work, os.O_RDONLY)
  try:
    outcome = ripper.lock_work(ctx, "/dev/sr1", work, other, "audio other")
  finally:
    os.close(lock)
    os.close(other)
  assert outcome == ripper.BUSY
  assert "already being ripped" in ctx.log.path.read_text()


def test_unreadable_track_is_skipped(make_ctx):
  ctx = make_ctx(FakeDrive(PROPS_AUDIO, bad_tracks=(1,)))
  assert ripper.rip_disc(ctx, "/dev/sr0")
  assert files_under(ctx.root) == ["The Band/Album Name/track02.cdda.wav"]
  assert "skipped unreadable tracks: 1 (First Song)" in \
      ctx.log.path.read_text()


def test_flac_tracks_are_tagged(make_ctx, monkeypatch):
  monkeypatch.setattr(ripper, "have", lambda tool: True)
  tagged = []
  monkeypatch.setattr(ripper, "tag_flac",
                      lambda path, track, meta: tagged.append(track))
  drive = FakeDrive(PROPS_AUDIO)
  real_handle = drive.handle

  def handle(cmd):
    if cmd[0] == "flac":
      Path(arg_after(cmd, "-o")).write_bytes(b"flac")
      Path(cmd[-1]).unlink()
      return 0, "", ""
    return real_handle(cmd)

  drive.handle = handle
  ctx = make_ctx(drive)
  assert ripper.rip_disc(ctx, "/dev/sr0")
  assert tagged == [1, 2]
  assert files_under(ctx.root) == [
      "The Band/Album Name/track01.cdda.flac",
      "The Band/Album Name/track02.cdda.flac",
  ]


def test_rip_tv_dvd_rips_each_episode(make_ctx):
  drive = FakeDrive(PROPS_DVD, scan=hb_scan(1300, 1350, 2650, 20))
  ctx = make_ctx(drive, video_format="mkv")
  assert ripper.rip_disc(ctx, "/dev/sr0")
  assert files_under(ctx.root) == [
      "MY_DISC/MY_DISC_t01.mkv", "MY_DISC/MY_DISC_t02.mkv",
  ]
  encodes = [c for c in drive.commands("HandBrakeCLI") if "-o" in c]
  assert [arg_after(c, "-Z") for c in encodes] == ["Fast 720p30"] * 2


def test_rip_movie_dvd_rips_its_only_long_title(make_ctx):
  drive = FakeDrive(PROPS_DVD, scan=hb_scan(120, 6000))
  ctx = make_ctx(drive)
  assert ripper.rip_disc(ctx, "/dev/sr0")
  assert files_under(ctx.root) == ["MY_DISC/MY_DISC.mkv"]
  assert arg_after(drive.commands("HandBrakeCLI")[-1], "-t") == "2"


def test_rip_skips_disc_without_long_titles(make_ctx):
  drive = FakeDrive(PROPS_DVD, scan=hb_scan(120, 300))
  ctx = make_ctx(drive, min_video_secs=600)
  assert not ripper.rip_disc(ctx, "/dev/sr0")
  assert "no titles of 10+ min" in (ctx.root.parent / "rip.log").read_text()


def test_rip_data_disc_and_post_command(make_ctx):
  drive = FakeDrive(PROPS_DVD)
  ctx = make_ctx(drive, eject=False, post_cmd="notify 'rip done'")
  assert ripper.rip_disc(ctx, "/dev/sr0")
  assert files_under(ctx.root) == ["MY_DISC/MY_DISC.iso"]
  assert drive.commands("eject") == []
  assert drive.commands("notify") == [
      ["notify", "rip done", str(ctx.root / "MY_DISC"), "data"],
  ]


def test_discs_sharing_a_name_share_a_folder(make_ctx):
  drive = FakeDrive(PROPS_DVD, scan=hb_scan(6000))
  ctx = make_ctx(drive, post_cmd="notify")
  for _disc in range(3):
    assert ripper.rip_disc(ctx, "/dev/sr0")
  assert files_under(ctx.root) == [
      f"MY_DISC/Disc {n}/MY_DISC.mkv" for n in (1, 2, 3)
  ]
  assert drive.commands("notify")[1] == [
      "notify", str(ctx.root / "MY_DISC" / "Disc 2"), "video",
  ]


def test_cds_sharing_a_name_share_a_folder(make_ctx):
  ctx = make_ctx(FakeDrive(PROPS_AUDIO))
  for _disc in range(2):
    assert ripper.rip_disc(ctx, "/dev/sr0")
  assert files_under(ctx.root) == [
      f"The Band/Album Name/Disc {n}/track0{t}.cdda.wav"
      for n in (1, 2) for t in (1, 2)
  ]


def test_name_in_use_by_another_rip(make_ctx):
  ctx = make_ctx(FakeDrive(PROPS_DVD, scan=hb_scan(6000)))
  other = ctx.inprogress / "MY_DISC"
  other.mkdir(parents=True)
  (other / ripper.MARKER).write_text("video other\n", encoding="utf-8")
  assert ripper.rip_disc(ctx, "/dev/sr0")
  assert files_under(ctx.root / "MY_DISC") == ["MY_DISC.mkv"]
  assert other.exists()


def test_destination_fills_free_disc_folders(make_ctx):
  ctx = make_ctx(FakeDrive(PROPS_DVD))
  (ctx.root / "X" / "Disc 2").mkdir(parents=True)
  assert ripper.destination(ctx, "X") == ctx.root / "X" / "Disc 1"
  assert ripper.destination(ctx, "Y") == ctx.root / "Y"


def test_empty_drive(make_ctx):
  ctx = make_ctx(FakeDrive(PROPS_EMPTY))
  assert not ripper.rip_disc(ctx, "/dev/sr0")
  assert "no disc" in ctx.log.path.read_text()


def test_unknown_cd_named_by_disc_id(make_ctx, monkeypatch):
  monkeypatch.setattr(ripper, "cd_info", lambda ctx, dev: CD_INFO.split(
      "CD-TEXT")[0])
  ctx = make_ctx(FakeDrive(PROPS_AUDIO))
  meta = ripper.audio_meta(ctx, "/dev/sr0")
  assert ripper.disc_name(ctx, "/dev/sr0", "audio", meta) == \
      f"Unknown Artist/cd_{meta.disc_id}"


def test_musicbrainz_names_cd(make_ctx, monkeypatch):
  class FakeMB:
    WebServiceError = Exception

    @staticmethod
    def get_releases_by_discid(disc_id, includes, cdstubs):
      return {"disc": {"release-list": [{
          "id": "mbid", "title": "Real Album",
          "artist-credit-phrase": "Real Band", "medium-list": [],
      }]}}

  monkeypatch.setattr(ripper, "musicbrainzngs", FakeMB)
  ctx = make_ctx(FakeDrive(PROPS_AUDIO), musicbrainz_contact="me@x")
  meta = ripper.audio_meta(ctx, "/dev/sr0")
  assert (meta.mbid, meta.name(0, "title")) == ("mbid", "Real Album")


def test_audio_meta_name_defaults():
  meta = AudioMeta(names={0: {"title": "A"}})
  assert (meta.name(0, "title"), meta.name(3, "title")) == ("A", None)


# ---------------------------------------------------------------------------
# Runner, watcher and listening
# ---------------------------------------------------------------------------

def test_runner_stop_kills_running_command():
  runner = ripper.Runner()
  raised = []

  def run():
    try:
      runner.run(["sleep", "30"])
    except ripper.Stopped:
      raised.append(True)

  thread = threading.Thread(target=run)
  thread.start()
  deadline = time.monotonic() + 5
  while not runner.procs and time.monotonic() < deadline:
    time.sleep(0.01)
  runner.stop()
  thread.join(5)
  assert raised == [True]
  with pytest.raises(ripper.Stopped):
    runner.run(["true"])


def test_watcher_rips_once_per_insertion(make_ctx, monkeypatch):
  drive = FakeDrive(PROPS_AUDIO)
  watcher = rip.Watcher(make_ctx(drive))
  ripped = []
  monkeypatch.setattr(rip, "rip_disc",
                      lambda ctx, dev: ripped.append(dev))
  monkeypatch.setattr(rip, "drive_node", lambda dev: 1)

  def check(props):
    drive.props = props
    watcher.check_drive("/dev/sr0")
    for thread in list(watcher.threads.values()):
      thread.join(5)

  check(PROPS_AUDIO)
  check(PROPS_AUDIO)
  check(PROPS_EMPTY)
  check(PROPS_AUDIO)
  assert ripped == ["/dev/sr0", "/dev/sr0"]


def test_watcher_rips_again_when_drive_reconnects(make_ctx, monkeypatch):
  watcher = rip.Watcher(make_ctx(FakeDrive(PROPS_AUDIO)))
  ripped = []
  monkeypatch.setattr(rip, "rip_disc",
                      lambda ctx, dev: ripped.append(dev))
  for node in (1, 1, 2):
    monkeypatch.setattr(rip, "drive_node", lambda dev: node)
    watcher.check_drive("/dev/sr0")
    for thread in list(watcher.threads.values()):
      thread.join(5)
  assert ripped == ["/dev/sr0", "/dev/sr0"]


def test_listen_quits_on_q(monkeypatch):
  checked = []
  monkeypatch.setattr(rip, "drives", lambda: ["/dev/sr0"])

  class Watcher:
    def check_drive(self, dev):
      checked.append(dev)

  keys = iter(["x", None, "q"])
  rip.listen(Watcher(), lambda secs: next(keys))
  assert checked == ["/dev/sr0"] * 3


def test_missing_tools(monkeypatch):
  monkeypatch.setattr(rip, "have", lambda tool: tool == "eject")
  monkeypatch.setattr(rip, "cdrom_id_command", lambda: None)
  monkeypatch.setattr(rip, "drives", lambda: [])
  errors, warnings = rip.missing_tools(ripper.RipSettings())
  assert any("HandBrakeCLI" in e for e in errors)
  assert any("udevadm" in e for e in errors)
  assert any("CD-Text" in w for w in warnings)
