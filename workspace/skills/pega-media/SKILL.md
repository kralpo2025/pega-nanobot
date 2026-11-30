---
name: pega-media
description: Download media for Pega — Instagram posts/reels, Spotify tracks, and similar links. Use when a user asks Pega to download a song, video, or post from a link. (Pega — the group bot.)
---

# pega-media

```bash
python3 tools/pega_media.py "<url>" [--audio|--video]
```

- Audio (default for Spotify / music links): 128k MP3.
- Video (default for video links): best MP4.
- Hard cap: **2 GB** per file (same cap as the selfbot; Telegram's own
  per-file limit is 2 GB too).
- Files land in `workspace/downloads/` (created on first use).

The script prints `{"ok": true, "file": "…", "title": "…", "size_mb": …}`.

## How to deliver

Send the resulting file to the user with the `message` tool's **media**
field (file path) — the channel sends it as a document/audio. For voice
messages, use `pega-tts` instead.

## Rules

- If the download fails (private post, region block, deleted link), say so
  plainly and name the reason the tool gave — don't retry endlessly.
- Never send a file bigger than 2 GB; the tool enforces the cap.
- Spotify tracks: yt-dlp resolves the track and downloads the best audio
  match (Spotify itself has no direct download endpoint).
