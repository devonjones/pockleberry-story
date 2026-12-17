#!/bin/sh
# Nightly (server cron): start Chatterbox on the 2060, act new stories, stop it again so it only
# borrows the GPU for this run. The trap stops it even if improve fails.
cd "$(dirname "$0")" || exit 1
trap 'docker compose --profile overnight stop chatterbox' EXIT
# Kokoro keeps the GPU memory its longest read needed (0.8 GB fresh, 1.9 GB after a story), and
# whisper grows the same way after an evening of talk (Chatterbox OOM'd 2026-12-16): restart both
# so Chatterbox (about 3.4 GB) fits on the 2060 beside qwen.
docker restart storybot-kokoro storybot-whisper >/dev/null && sleep 20
docker compose --profile overnight up -d chatterbox || exit 1
docker exec storybot-storyteller python -u /app/app.py improve
