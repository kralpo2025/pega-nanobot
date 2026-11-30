#!/usr/bin/env python3
"""Instagram / Spotify (and similar) downloads for Pega (Nanobot version).

Thin wrapper around yt-dlp. Audio defaults to 128k MP3; video to best MP4.
Files land in the workspace downloads/ directory and are capped at 2 GB
(the same cap as the user's selfbot; Telegram's own per-file limit is 2 GB).

Usage:
  python3 tools/pega_media.py "https://..." [--audio|--video] [--out downloads]
Prints {"ok": true, "file": "...", "size_mb": ...}.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
from pathlib import Path

MAX_MB = 2048


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("url")
    p.add_argument("--audio", action="store_true", help="audio only (default for music links)")
    p.add_argument("--video", action="store_true", help="video (default for video links)")
    p.add_argument("--out", default="downloads")
    args = p.parse_args()

    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    audio = args.audio or (not args.video and ("spotify" in args.url or "music" in args.url))

    import shutil

    ytdlp = shutil.which("yt-dlp")
    if not ytdlp:
        print(json.dumps({"ok": False, "error": "yt-dlp is not installed or not on PATH"},
                         ensure_ascii=False))
        return 1
    cmd = [ytdlp, "--no-playlist", "--max-filesize", f"{MAX_MB}M"]
    if audio:
        cmd += ["-f", "bestaudio[ext=m4a]/bestaudio", "--extract-audio",
                "--audio-format", "mp3", "--audio-quality", "128K"]
    else:
        cmd += ["-f", "best[ext=mp4]/best"]
    cmd += ["-o", str(out_dir / "%(title).80s.%(ext)s"), "--print-json", args.url]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
    except subprocess.TimeoutExpired:
        print(json.dumps({"ok": False, "error": "download timed out (10 min)"}, ensure_ascii=False))
        return 1
    if proc.returncode != 0:
        print(json.dumps({"ok": False, "error": (proc.stderr or proc.stdout)[-500:]},
                         ensure_ascii=False))
        return 1
    info = None
    for line in proc.stdout.splitlines():
        line = line.strip()
        if line.startswith("{"):
            try:
                info = json.loads(line)
            except ValueError:
                pass
    if not info:
        print(json.dumps({"ok": False, "error": "yt-dlp returned no file info"}, ensure_ascii=False))
        return 1
    # The requested file is the one yt-dlp wrote last in the out dir.
    files = sorted(out_dir.glob("*"), key=os.path.getmtime)
    if not files:
        print(json.dumps({"ok": False, "error": "no file produced"}, ensure_ascii=False))
        return 1
    newest = files[-1]
    print(json.dumps({
        "ok": True,
        "file": str(newest),
        "title": info.get("title", ""),
        "duration_s": info.get("duration"),
        "size_mb": round(newest.stat().st_size / 1024 / 1024, 2),
    }, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
