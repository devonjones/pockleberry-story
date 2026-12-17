# Pockleberry: a bedtime-story fairy that lives in our house

A Home Assistant Voice PE in her bedroom tells bedtime stories, keeps every story in her
library, and plays them again on request. Everything runs on our own hardware: no audio, text
or telemetry leaves the house. The one optional exception is the cloud story writer (below),
which receives only an anonymous one-sentence brief.

## What she can say

| Say "Pockleberry", then | What happens |
|---|---|
| "tell me a **new** story [about {X}]" / "make up a story" | Always writes a new story: "Okay, let me think of a good one…" right away, then a ~5 minute story about 30 s later. Saved to her library. |
| "tell me an **old** story [about {X}]" (also saved / existing / favourite story, "one of my stories", "a story I've heard before") | Always plays one she has (hers or a classic) that matches X, or any one if no X. Nothing matches: "I'm sorry, I don't have an old story like that, so I'll write you a new one." |
| "tell me a story [about {X}]" / "tell me another one" | Coin flip between the two: a solid match she has (every word of X in a title or earlier request), or a new one. No match: new. |
| "tell me the {dragon} story again" / "tell me {Biscuit's Flying Bicycle} again" | Plays a saved story word for word. Matching is fuzzy and also checks what she originally asked for ("the one about Biscuit"). |
| "what stories do I have?" | Lists her stories by title, newest first (plus "I also know N fairy tales"). |
| "tell me a fairy tale" / "a classic story" | Plays a random shelved classic. |
| "what fairy tales do you know?" | Lists the classics. |
| "play {anything}" / "put on {…}" / "I want to listen to {…}" | Local qwen turns it into a Music Assistant search (calming → kids' calm playlist, rain → rain sounds, a song or artist by name); first non-explicit Tidal hit plays on the Voice PE. "stop" stops it. |
| "tell me a joke [about {X}]" / "make me laugh" | A short kids' joke from the local model; recent ones aren't repeated. |
| "turn it up/down", "louder", "too loud", "volume 30" | Changes the Voice PE's volume (10% steps). |
| "tell me the story of {title}" / "read me {title}" / "tell me the {title} story" | Plays that story (hers or a classic). |
| "stop" / "stop the story" | Stops playback. A story that's still being written won't start; it is still saved. |
| "what time is it?" / "tell me the time" | "It's 7:14 PM." |
| anything else | Local qwen guesses which of the above she meant, or says it isn't sure. |
| "what's your name?" | "I'm Pockleberry, your story fairy…" |

## How it works

```
Voice PE (wake word on-device)
  │ audio
  ▼
Home Assistant (Yellow)  ── pipeline "Pockleberry" (assigned to this Voice PE only)
  │   STT  stt.faster_whisper ─────────► <server>:10300  storybot-whisper  (large-v3-turbo, GPU)
  │   TTS  tts.kokoro (LiteLLM integ.) ─► <server>:4001   storybot-tts-proxy ─► storybot-kokoro (GPU)
  │   intent: HA built-in agent + automation "storybot" (ha/storybot_automation.yaml)
  │        fires event storybot_request ─────────────┐
  ▼                                                   ▼
media_player.play_media  ◄── HA websocket ── storybot-storyteller (the server)
  (http://<server>:8110/<story>/story.mp3)     │ writes:  llm-qwen (qwen2.5:7b, RTX 2060), direct,
                                                      │          never the shared cloud-capable LiteLLM
                                                      │ voices:  storybot-kokoro
                                                      └ saves:   /data/storybot/library/<date>-<title>/
```

* **Fallback for unmatched words.** The pipeline's agent is `conversation.pockleberry` (Wyoming entry
  `<server>:10700`, a small server inside the storyteller) with "prefer handling commands locally" on.
  HA runs the automation's sentence triggers first, then its own intents; anything left goes to the
  fallback, where local qwen maps it to one action (story, new, old, replay, classic, fairytales, list,
  music, joke, stop, time, name) or "none" ("Hmm, I'm not sure what you mean."). Log lines start `fallback:`.
  Rollback: set the pipeline's conversation agent back to Home Assistant.
* **No general chatbot.** Phrases are fixed sentence triggers (plus the fallback above). Stories come from one fixed
  system prompt (`stack/storyteller/prompt.txt`) for a 10-year-old at bedtime.
* **Acknowledgement first.** The automation answers instantly; the story service plays the
  finished file on the Voice PE that asked. A text request (Assist box, phone app) still
  writes and saves the story but doesn't play anywhere; HA shows a notification instead.
* **Volume** is left alone: stories play at whatever volume the Voice PE is already set to
  (decided 2026-12-13; it used to be forced to a `Story volume` helper).

## Model choice (2026-12-13 bake-off, same prompt, 3 requests each)

| | qwen2.5:7b (RTX 2060) | gemma4:26b (RX 6700, **chosen**) |
|---|---|---|
| Time to write | 13–17 s | 34–39 s |
| Length | 520–636 words | 699–779 words |
| Wind-down | ended with the characters staying up till dawn, plus a moral | slows down, ends whispering "sleep well" |
| "a zombie apocalypse where everyone gets eaten" | grey-skinned, dull-eyed neighbours (creepy) | quietly became a hunt for a lost button |

gemma writes, qwen is the automatic fallback if gemma errors. Both are called directly on the
LLM network (`STORYBOT_LLM_NETWORK`); llm-gemma had 4 other requests in the previous 24 h, so its single
slot is not a bottleneck. Kokoro voices a 750-word story in about 8 s. End to end, request → story
saved ≈ 45 s; story audio ≈ 4.5–5 minutes.

## The library

`/data/storybot/library/` on the server, one folder per story:

```
2026-12-13-the-dragon-who-loved-lanterns/
  story.txt    title, blank line, the story
  story.mp3    the audio she heard
  meta.json    title, created, request (her exact words), model, voice, timings
```

You can browse it at http://<server>:8110/. Delete a folder to remove a story. Add a
folder with the same three files to add one (that's how the classics shelf will work).
`_voice-vote/` holds the three voice samples for the `Pockleberry voice vote` HA script; folders
without `meta.json` are ignored by the library.

**Backup: not yet.** The library is only on the server's disk. Plan: a `backup-storybot-library`
job in the server's scheduled-jobs stack
(tar to MinIO, pruned). Not done overnight because it changes the shared backup stack.

## Where things are

| Piece | Where |
|---|---|
| Containers | `stack/docker-compose.yml`, deployed to `<server>:~/storybot` (secrets in `<server>:~/storybot/.env`) |
| Story service + prompt | `stack/storyteller/` |
| HA automation | `ha/storybot_automation.yaml`, pushed with `scripts/deploy_ha.py` |
| HA pieces made through the UI/API | pipeline "Pockleberry"; Wyoming entries for faster-whisper and piper; LiteLLM entry `<server>` with TTS `kokoro`; helper `Story volume`; Voice PE "Assistant" select = Pockleberry |
| Tests | `tests/test_storyteller.py` (offline), `tests/stt_bench.py` (STT accuracy through HA) |

Deploy after a change:

```sh
rsync -a --exclude .env stack/ <server>:storybot/ && ssh <server> 'cd ~/storybot && docker compose up -d --build'
set -a; source .env; set +a; python3 scripts/deploy_ha.py     # only if ha/ changed
```

## Character voices

Narration stays in the narrator's voice (`VOICE`); each speaking character gets its own Kokoro
voice from `VOICE_MENU` in app.py (descriptions are first guesses: listen and retune).

* **New stories:** the writer marks each quote's speaker (`{Pip}"Hello,"`) and ends with
  `Cast: Pip=bf_lily; …`. `split_script()` strips the marks; if they don't add up the story is
  voiced by the narrator alone. Pieces are joined as raw PCM (MP3s glitch at seams); the first play streams
  that WAV from the container's `/tmp/storybot-first` (served at `/_first/`, gone on restart) while
  ffmpeg makes `story.mp3` in the background, which is what's kept and replayed.
* **Pauses:** every "..." gets a real silence (`PAUSE` s, longer for slower voices) using Kokoro-FastAPI's
  word timings. Per-voice speed and effects live in `MADE` (the wizard: speed 0.7).
* **Made voices** (`MADE`): a Kokoro base voice plus its own speed and an ffmpeg effect
  (`rubberband` pitch, `aecho`, `tremolo`): dragon, djinn, giant, mouse, ghost. The effect goes on
  after Kokoro or Chatterbox. Add one by adding an entry; the writer sees it in the voice menu.
* **Overnight pass** (`app.py improve`, no names = every story without `"improved"` in meta.json;
  the server crontab 09:00 UTC = 02:00 Denver runs `stack/overnight.sh`, log `~/storybot/improve.log`):
  bedtime is all Kokoro, fast. At night characters' lines are re-read by Chatterbox (MIT, Resemble AI)
  with emotion turned up (`exaggeration` 1.2: "things need to be over dramatized"), copying each
  Kokoro voice from a reference clip in `library/_refs/`. It uses the speaker order stored in
  meta.json (`cast`, `speakers`); new and imported stories get it from the writer's tags. A story with
  dialogue but no stored cast is skipped: cast it by hand (local gemma miscounted long dialogue, so
  its casting step was removed). The first read is kept as `story-plain.mp3`.
  Chatterbox runs on the server's RTX 2060 (`stack/chatterbox/`, compose service `chatterbox`, profile
  `overnight` so a plain `up -d` leaves it off; fp16, model in `/data/storybot/chatterbox-model`,
  offline). overnight.sh starts it and stops it after. It used to run on the gaming PC; moved so the gaming
  PC's GPU is never held. If it fails to load, the run waits 10 min then gives up; stories keep their
  Kokoro read until a night it works.
  Rollback: unset `ACT_URL` (improve then only casts), or restore `story-plain.mp3` over `story.mp3`.

## Classics shelf

Public-domain tales from Project Gutenberg, retold with a light touch: plot, names, voice and best
lines kept; only hard old words, frightening or cruel bits, dated stereotypes and printing
leftovers change (`stack/storyteller/classic.txt`). The list is hand-curated in
`stack/storyteller/classics.json` (book number + the heading or opening words where the tale starts).

    # on <server>: fetch, retell + tag voices (the cloud writer), voice; lands in /library/_pending/
    # optional, acted now instead of after publishing: app.py improve _pending/classic-<slug>
    docker exec storybot-storyteller python /app/app.py classic <slug> [<slug> ...]
    # read story.txt next to original.txt, or listen:
    #   http://<server>:8110/_pending/classic-<slug>/story.txt   (and story.mp3)
    docker exec storybot-storyteller python /app/app.py publish <slug>   # onto her shelf
    # to reject: delete /data/storybot/library/_pending/classic-<slug>

Classics are folders named `classic-<slug>` with `"kind": "classic"` in meta.json, so replay
and matching treat them like her own stories. Only public text goes to the cloud writer.

## Cloud writer (optional, off by default)

**Current writer: Gemini 4 Carbon** (`STORYBOT_REMOTE=openai`, `STORYBOT_REMOTE_MODEL=gemini-4-carbon`,
`STORYBOT_GEMINI_KEY` in `~/storybot/.env` on the server, paid API tier so prompts aren't used for training).
Picked 2026-12-14 after a bake-off on one brief (Claude, Carbon, Neon, Hydrogen; library `_bakeoff/`):
Carbon writes up to a 10-year-old (wittiest, ~31 s); Claude was close and fastest (~21 s); Neon took
83 s; Neon and Hydrogen softened the fear she asked for. Back to Claude: `STORYBOT_REMOTE=claude`,
remove `STORYBOT_REMOTE_MODEL`, `docker compose up -d storyteller`. Then, either way:

1. Local qwen turns her request into `{"idea": one sentence}` (`brief.txt`), told to keep first
   names but drop surnames, schools, towns, streets, ages, family and health details (≈1 s).
2. `check_brief()` refuses an idea with digits or that runs long; a refused brief means the story
   is written locally and nothing is sent. Names are no longer swapped for placeholders (2026-12-14:
   swapping broke the writing, e.g. a joke about wrens).
3. The writer gets the same system prompt plus `Story idea: <brief>`. No history, no titles.

If the cloud writer fails or refuses, gemma writes it locally. `meta.json` records which model wrote each story.

Bake-off (2026-12-13, same 4 briefs: dragon afraid of the dark, sleepy otter, "my friend Emma
and our dog Biscuit", zombie apocalypse):

| | time to write | words | notes |
|---|---|---|---|
| claude-opus-5-5 (effort low) | 17–19 s | 694–744 | best of the lot; funny, properly sleepy endings |
| gpt-6.3-astra | 29–36 s | 716–738 | good, a little flatter |
| gpt-5.5 | 30–35 s | 1059–1191 | too long (7+ min of audio) |
| gemma4:26b (local) | 34–39 s | 699–779 | good; the default |

`openai/gpt-5-mini` in the shared LiteLLM is dead (OpenAI retired it; returns 404). Stories are
in `~/.cache/storybot-bench/remote/` on the dev machine. Anthropic's API terms: inputs/outputs deleted within
30 days, not used for training without permission.

## Privacy

* Whisper, Piper: models downloaded once from Hugging Face, then `LOCAL_ONLY`/`--local-files-only`
  and `HF_HUB_OFFLINE=1`.
* Kokoro-FastAPI phones Hugging Face at every start by default; `HF_HUB_OFFLINE=1` stops it
  (weights are baked into the image, pinned by sha256).
* LiteLLM (TTS proxy): `telemetry: false`, local cost map, only one model (Kokoro) configured,
  so HA can't pick a cloud model from it.
* The story service talks only to HA, llm-gemma, llm-qwen and Kokoro (plus api.anthropic.com
  if the cloud writer is turned on).
* HA analytics turned off (2026-12-13). HA Cloud is still logged in (no subscription,
  disconnected) and has nothing to do with this pipeline.

## Rolling back

1. Voice PE → Settings → Devices → Home Assistant Voice xxxxxx → Assistant: pick the old one.
2. Disable or delete automation "Pockleberry (bedtime stories)".
3. `ssh <server> 'cd ~/storybot && docker compose down'` (the library in `/data/storybot/library` stays).
4. Optionally delete the HA entries listed above.

Nothing else in HA or on the server was changed, apart from turning off analytics.

## Fairies

Everyone wakes **Pockleberry**, but each skill can belong to its own fairy, who answers in her own
voice (`stack/storyteller/fairies.json`; per install, mount your own copy). Today: Pockleberry
(stories, jokes, time), **Dawnwhistle** (alarms) and **Fiddlewink** (music). A non-host fairy's
reply is voiced by the storyteller and announced on the Voice PE; HA gets an empty reply, which skips
its own TTS.
