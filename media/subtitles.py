"""OpenSubtitles: `scan` downloads missing subtitles to tmp/subtitles,
mirroring root; `apply` embeds them."""

import argparse
import glob
import json
import re
import struct
import sys
from collections import Counter
from pathlib import Path
from urllib.error import HTTPError, URLError

from common.cli import DEFAULT_TMP_DIR
from common.ffmpeg import ffprobe_json
from common.files import iter_files, iter_queued_files
from common.http import USER_AGENT, fetch, fetch_json
from common.ui import note, report, warn

from .kinds import MOVIE, is_video
from .video import guess_episode, guess_movie, read_tags, remux

DEFAULT_SUBTITLES_DIR = str(Path(DEFAULT_TMP_DIR) / "subtitles")
API_KEY_ENV = "CURATOR_OPENSUBTITLES_API_KEY"
USERNAME_ENV = "CURATOR_OPENSUBTITLES_USERNAME"
PASSWORD_ENV = "CURATOR_OPENSUBTITLES_PASSWORD"

OPENSUBTITLES_URL = "https://api.opensubtitles.com/api/v1"
OSHASH_CHUNK = 64 * 1024


class DownloadLimitReached(Exception):
  """OpenSubtitles refused a download (406): the daily quota is used
  up, so every further download would fail too."""


def download_limit_message(exc):
  """OpenSubtitles' explanation of a 406, e.g. when the quota
  renews."""
  try:
    return json.loads(exc.read())["message"].strip()
  except (OSError, ValueError, KeyError, TypeError, AttributeError):
    return "daily download limit reached"


def oshash(path):
  """OpenSubtitles' file hash: size plus the 64-bit sums of the first
  and last 64 KiB."""
  size = path.stat().st_size
  if size < OSHASH_CHUNK * 2:
    raise ValueError("file too small to hash")
  total = size
  with open(path, "rb") as f:
    for offset in (0, size - OSHASH_CHUNK):
      f.seek(offset)
      words = struct.unpack("<8192Q", f.read(OSHASH_CHUNK))
      total += sum(words)
  return f"{total & 0xFFFFFFFFFFFFFFFF:016x}"


class OpenSubtitles:
  def __init__(self, api_key, token=None):
    self.api_key = api_key
    self.token = token

  def headers(self):
    headers = {"Api-Key": self.api_key, "User-Agent": USER_AGENT}
    if self.token:
      headers["Authorization"] = f"Bearer {self.token}"
    return headers

  def call(self, endpoint, params=None, body=None):
    return fetch_json(
        f"{OPENSUBTITLES_URL}/{endpoint}", params, self.headers(), body,
    )

  def login(self, username, password):
    self.token = self.call(
        "login", body={"username": username, "password": password},
    )["token"]

  def languages(self):
    """{lowercased code: code} of every subtitle language."""
    data = self.call("infos/languages").get("data", [])
    return {d["language_code"].lower(): d["language_code"] for d in data}

  def search(self, **params):
    return self.call("subtitles", {
        k: v for k, v in params.items() if v is not None
    }).get("data", [])

  def download(self, file_id):
    try:
      link = self.call("download", body={"file_id": file_id})["link"]
    except HTTPError as exc:
      if exc.code == 406:
        raise DownloadLimitReached(
            download_limit_message(exc)) from exc
      raise
    return fetch(link, headers={"User-Agent": USER_AGENT})


def opensubtitles_client(args):
  """An OpenSubtitles client, logged in if credentials are set, or
  None if there's no API key."""
  if not args.opensubtitles_api_key:
    note(
        "no OpenSubtitles API key (--opensubtitles-api-key or "
        f"${API_KEY_ENV}) -- not downloading subtitles."
    )
    return None
  client = OpenSubtitles(args.opensubtitles_api_key)
  username = getattr(args, "opensubtitles_username", None)
  if username:
    client.login(username, args.opensubtitles_password)
  return client
# ISO 639-1 -> ISO 639-2 codes (first is written; any is recognized).
LANGUAGE_CODES = {
    "af": ("afr",), "an": ("arg",), "ar": ("ara",), "as": ("asm",),
    "az": ("aze",), "be": ("bel",), "bg": ("bul",), "bn": ("ben",),
    "br": ("bre",), "bs": ("bos",), "ca": ("cat",), "cs": ("cze", "ces"),
    "cy": ("wel", "cym"), "da": ("dan",), "de": ("ger", "deu"),
    "el": ("gre", "ell"), "en": ("eng",), "eo": ("epo",), "es": ("spa",),
    "et": ("est",), "eu": ("baq", "eus"), "fa": ("per", "fas"),
    "fi": ("fin",), "fr": ("fre", "fra"), "ga": ("gle",), "gd": ("gla",),
    "gl": ("glg",), "he": ("heb",), "hi": ("hin",), "hr": ("hrv",),
    "hu": ("hun",), "hy": ("arm", "hye"), "ia": ("ina",), "id": ("ind",),
    "ig": ("ibo",), "is": ("ice", "isl"), "it": ("ita",), "ja": ("jpn",),
    "ka": ("geo", "kat"), "kk": ("kaz",), "km": ("khm",), "kn": ("kan",),
    "ko": ("kor",), "ku": ("kur",), "lb": ("ltz",), "lt": ("lit",),
    "lv": ("lav",), "mk": ("mac", "mkd"), "ml": ("mal",), "mn": ("mon",),
    "mr": ("mar",), "ms": ("may", "msa"), "my": ("bur", "mya"),
    "nb": ("nob",), "ne": ("nep",), "nl": ("dut", "nld"), "nn": ("nno",),
    "no": ("nor",), "oc": ("oci",), "or": ("ori",), "pa": ("pan",),
    "pl": ("pol",), "ps": ("pus",), "pt": ("por",), "ro": ("rum", "ron"),
    "ru": ("rus",), "sd": ("snd",), "si": ("sin",), "sk": ("slo", "slk"),
    "sl": ("slv",), "so": ("som",), "sq": ("alb", "sqi"), "sr": ("srp",),
    "sv": ("swe",), "sw": ("swa",), "ta": ("tam",), "te": ("tel",),
    "th": ("tha",), "tk": ("tuk",), "tl": ("tgl",), "tr": ("tur",),
    "tt": ("tat",), "uk": ("ukr",), "ur": ("urd",), "uz": ("uzb",),
    "vi": ("vie",), "zh": ("chi", "zho"),
}
# Subtitle codec to embed as, per container; others get a sidecar .srt.
SUBTITLE_CODECS = {
    ".mkv": "srt", ".mp4": "mov_text", ".m4v": "mov_text",
    ".mov": "mov_text", ".webm": "webvtt",
}


# Language tags meaning "unknown"; such subtitles count as present.
UNTAGGED = {"", "und"}
SUBTITLE_EXTENSIONS = (".srt", ".ass", ".ssa", ".vtt", ".sub")


# OpenSubtitles' codes: ISO 639-1, sometimes with a region ("pt-BR").
SUB_LANG_RE = re.compile(r"([a-z]{2})(?:-([a-z]{2}))?", re.IGNORECASE)


def subtitle_language(text):
  """argparse type: "PT-br" -> "pt-BR"; rejects other shapes."""
  match = SUB_LANG_RE.fullmatch(text.strip())
  if not match:
    raise argparse.ArgumentTypeError(
        f"{text!r} isn't an OpenSubtitles language code "
        f"(e.g. en, fr, pt-BR)"
    )
  base, region = match.groups()
  return base.lower() + (f"-{region.upper()}" if region else "")


def base_language(lang):
  """"pt-BR" -> "pt"."""
  return lang.split("-")[0].lower()


def language_codes(lang):
  """Every tag `lang` subtitles might carry: "pt-BR" -> ("pt-BR",
  "pt", "por")."""
  base = base_language(lang)
  return (lang, base, *LANGUAGE_CODES.get(base, ()))


def iso639_2(lang):
  base = base_language(lang)
  return LANGUAGE_CODES.get(base, (base,))[0]


def subtitle_streams(path):
  return [
      s for s in ffprobe_json(path).get("streams", [])
      if s.get("codec_type") == "subtitle"
  ]


def sidecar_subtitles(path):
  """Subtitle files named after `path`, e.g. "<stem>.srt" or
  "<stem>.en.srt"."""
  stem = glob.escape(path.stem)
  return sorted({
      sidecar
      for ext in SUBTITLE_EXTENSIONS
      for pattern in (f"{stem}{ext}", f"{stem}.*{ext}")
      for sidecar in path.parent.glob(pattern)
  })


def sidecar_language(sidecar, video):
  """"en" for "<stem>.en.srt"; "" for "<stem>.srt"."""
  return sidecar.name[len(video.stem):-len(sidecar.suffix)].lstrip(".")


def accepted_languages(lang):
  """Lowercased tags that count as `lang` subtitles. Untagged ones
  count, so nothing gets doubled up."""
  return {code.lower() for code in language_codes(lang)} | UNTAGGED


def tag_matches(tag, accepted):
  """True if a language tag ("en", "en-US", "eng") is accepted."""
  tag = tag.lower().replace("_", "-")
  return tag in accepted or tag.split("-")[0] in accepted


def has_sidecar(path, lang, accepted=None):
  """True if a `lang` or untagged subtitle file is named after `path`
  ("<stem>.en.srt", "<stem>.en.forced.srt", ...). `path` itself
  needn't exist."""
  accepted = accepted or accepted_languages(lang)
  return any(
      tag_matches(part, accepted)
      for sidecar in sidecar_subtitles(path)
      for part in sidecar_language(sidecar, path).split(".")
  )


def has_subtitles(path, lang):
  """True if `path` has `lang` or untagged subtitles, embedded or
  alongside."""
  accepted = accepted_languages(lang)
  return has_sidecar(path, lang, accepted) or any(
      tag_matches(stream.get("tags", {}).get("language") or "", accepted)
      for stream in subtitle_streams(path)
  )


def search_params(path, kind):
  """OpenSubtitles search params for a `kind` video, from its tags,
  else its path."""
  tags = read_tags(path)
  guess = guess_movie(path) if kind == MOVIE else guess_episode(path)
  fields = {k: tags.get(k) or v for k, v in guess.items()}
  if kind == MOVIE:
    return {"query": fields["title"], "year": fields["year"],
            "type": "movie"}
  return {
      "query": fields["show"], "season_number": fields["season"],
      "episode_number": fields["episode"], "type": "episode",
  }


def pick_subtitle(results):
  """file_id of the best result (hash match, then most downloaded)."""
  ranked = sorted(results, reverse=True, key=lambda r: (
      bool(r["attributes"].get("moviehash_match")),
      r["attributes"].get("download_count", 0),
  ))
  for result in ranked:
    files = result["attributes"].get("files") or []
    if files:
      return files[0]["file_id"]
  return None


def find_subtitle(client, path, kind, lang):
  """file_id of the best `lang` subtitle for `path`, or None."""
  try:
    results = client.search(languages=lang, moviehash=oshash(path))
  except ValueError:
    results = []
  if not any(r["attributes"].get("moviehash_match") for r in results):
    results += client.search(languages=lang,
                             **search_params(path, kind))
  return pick_subtitle(results)


def embed_subtitle(path, srt_path, lang):
  """Mux `srt_path` into `path` as a `lang` subtitle stream."""
  index = len(subtitle_streams(path))
  codec = SUBTITLE_CODECS[path.suffix.lower()]
  remux(path, [
      "-map", "1", f"-c:s:{index}", codec,
      f"-metadata:s:s:{index}", f"language={iso639_2(lang)}",
  ], extra_inputs=[srt_path])


def save_subtitle(path, data, lang):
  """Embed `data` in `path`, or save it alongside if the container
  can't hold text subtitles. Returns where it went."""
  srt_path = path.with_name(f"{path.stem}.{lang}.srt")
  srt_path.write_bytes(data)
  if path.suffix.lower() not in SUBTITLE_CODECS:
    return srt_path
  try:
    embed_subtitle(path, srt_path, lang)
  finally:
    srt_path.unlink()
  return path


def subtitle_file(subtitles_dir, root, video, lang):
  """Where `scan` saves `video`'s subtitles."""
  rel_dir = video.parent.relative_to(root)
  return Path(subtitles_dir) / rel_dir / f"{video.stem}.{lang}.srt"


def download_subtitle(client, video, kind, dest, lang):
  """Save `video`'s best `lang` subtitles to `dest`, unless some are
  already queued beside it or in `video`. Returns "downloaded",
  "present", "missing" or "error"; raises DownloadLimitReached."""
  try:
    if (has_sidecar(dest.with_name(video.name), lang)
            or has_subtitles(video, lang)):
      return "present"
    file_id = find_subtitle(client, video, kind, lang)
    if file_id is None:
      warn(f"No {lang} subtitles found for {video}")
      return "missing"
    data = client.download(file_id)
  except (HTTPError, URLError, OSError, RuntimeError, KeyError,
          ValueError) as exc:
    warn(f"Subtitle download failed for {video}: {exc}")
    return "error"
  dest.parent.mkdir(parents=True, exist_ok=True)
  dest.write_bytes(data)
  print(f"Subtitles: {dest}")
  return "downloaded"


def verified_language(client, lang):
  """`lang` as OpenSubtitles spells it. Exits if it's unsupported;
  if the list can't be fetched, `lang` is used unchecked."""
  try:
    known = client.languages()
  except (HTTPError, URLError, OSError, ValueError, KeyError) as exc:
    warn(f"Couldn't fetch OpenSubtitles' languages ({exc}); using "
         f"{lang!r} unchecked.")
    return lang
  if lang.lower() not in known:
    sys.exit(f"Error: OpenSubtitles has no {lang!r} subtitles. Codes: "
             f"{', '.join(sorted(known.values()))}")
  return known[lang.lower()]


def subtitle_setup(args):
  """(client, language) for downloading subtitles, or None if
  there's no API key. Exits on an unsupported --sub-lang."""
  client = opensubtitles_client(args)
  if client is None:
    return None
  return client, verified_language(client, args.sub_lang)


def queue_subtitles(root, client, lang, subtitles_dir, videos):
  """Download `lang` subtitles for each (video, kind) of `videos`
  lacking them, stopping at OpenSubtitles' daily download limit."""
  counts = Counter()
  for video, kind in videos:
    try:
      counts[download_subtitle(
          client, video, kind,
          subtitle_file(subtitles_dir, root, video, lang), lang,
      )] += 1
    except DownloadLimitReached as exc:
      warn(f"OpenSubtitles download limit reached, stopping: {exc}")
      break
  print(
      f"\n{counts['downloaded']} subtitle file(s) downloaded, "
      f"{counts['present']} already present, {counts['missing']} not "
      f"found, {counts['error']} error(s)."
  )


def subtitle_target(srt, dest_dir):
  """(video, lang) for a queued "<stem>.<lang>.srt", or None."""
  stem, _, lang = srt.name[:-len(".srt")].rpartition(".")
  for video in filter(is_video, iter_files(dest_dir)):
    if video.stem == stem:
      return video, lang
  return None


def apply_subtitle(srt, video, lang, dry_run):
  """Embed `srt` in `video` unless it already has `lang` subtitles.
  Returns True if it did (or would)."""
  if has_subtitles(video, lang):
    print(f"Keeping existing {lang} subtitles: {video}")
    return False
  dest = video if dry_run else save_subtitle(video, srt.read_bytes(), lang)
  report("subtitle", dest, dry_run)
  return True


def apply_subtitles(root, subtitles_dir, dry_run):
  """Embed every queued subtitle file. Returns how many were."""
  added = 0
  for srt, dest_dir in iter_queued_files(subtitles_dir, root):
    target = subtitle_target(srt, dest_dir)
    if target is None:
      warn(f"No video for queued subtitles: {srt}")
      continue
    try:
      added += apply_subtitle(srt, *target, dry_run)
    except (OSError, RuntimeError) as exc:
      warn(f"Failed to add subtitles to {target[0]}: {exc}")
  return added
