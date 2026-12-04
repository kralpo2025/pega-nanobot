# Pega (Nanobot version) — VibeNest Dockerfile
# python:3.13-slim matches the proven nanobot-vibenest pattern.
FROM python:3.13-slim

# Cache-bust: change this on every fix round so VibeNest rebuilds the
# image from the current repo instead of reusing a stale cached image.
ARG PEGA_BUILD=round6-20261204

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    NANOBOT_HOME=/home/nanobot/.nanobot \
    HOME=/home/nanobot

RUN apt-get update \
 && apt-get install -y --no-install-recommends ffmpeg git curl \
 && rm -rf /var/lib/apt/lists/*

# Nanobot 0.4.2 (pinned) + skill dependencies. The telegram channel needs
# python-telegram-bot[socks,webhooks] + socksio + python-socks, which pip
# install nanobot-ai alone does NOT pull in.
RUN pip install --no-cache-dir \
      nanobot-ai==0.4.2 \
      "python-telegram-bot[socks,webhooks]>=22.6,<23.0" \
      socksio python-socks \
      ddgs edge-tts yt-dlp httpx cryptography

# PEGA patch: self-service first model (/pegamodel), channel-level gate,
# identity scrub, silence. Anchored to nanobot 0.4.2; the script fails the
# image build loudly if the installed version or any anchor differs.
COPY patches/ /tmp/pega-patches/
RUN python3 /tmp/pega-patches/patch_nanobot_0.4.2.py

WORKDIR /home/nanobot/.nanobot
COPY data/config.json /home/nanobot/.nanobot/config.json
COPY workspace/ /home/nanobot/.nanobot/workspace/
COPY start.sh /home/nanobot/start.sh
RUN chmod +x /home/nanobot/start.sh \
 && mkdir -p /home/nanobot/.nanobot/workspace/downloads /home/nanobot/.nanobot/workspace/voice

EXPOSE 18790
CMD ["/home/nanobot/start.sh"]
