#!/usr/bin/env bash
# Render the same bedtime passage in each candidate Kokoro voice, for the family vote.
# Usage: scripts/voice_samples.sh [outdir] [voice...]   (runs against the tts-proxy on the server)
set -euo pipefail
out=${1:-samples}; shift || true
voices=("${@:-af_heart bf_emma bm_fable}")
read -ra voices <<<"${voices[*]}"
text="Once upon a time, at the very edge of a sleepy little town, there lived a hedgehog named Pip who collected moonbeams in a jam jar. Every night, he would tiptoe across the garden, hold up his jar, and wait. And tonight, the moon leaned down, just a little, and whispered, goodnight, Pip."
mkdir -p "$out"
n=0; words=(one two three four five six)
for v in "${voices[@]}"; do
  curl -sf -m120 http://${STORYBOT_HOST:?source .env}:4001/v1/audio/speech -H "Authorization: Bearer ${STORYBOT_TTS_KEY:?source .env}" -H "Content-Type: application/json" \
    -d "$(python3 -c 'import json,sys;print(json.dumps({"model":"kokoro","voice":sys.argv[1],"input":sys.argv[2],"response_format":"mp3"}))' "$v" "This is voice ${words[$n]}. $text")" \
    -o "$out/$v.mp3"
  echo "$out/$v.mp3"; n=$((n+1))
done
