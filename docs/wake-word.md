# Phase 4: Pockleberry's own wake word

Status (2026-12-16): round 1 trained, synthetic voices only (no recordings of the family), not flashed.
MicroWakeWord "Good": recall 94.4%, 0.31 false accepts/h, cutoff 0.91, window 3 (2 days 7.5 h on the 2060).
Files on <server>: `/data/storybot/wake/trained_wake_words/pockleberry.tflite` and
`/data/storybot/wake/output/2026-12-15-02-11-04-pockleberry-50000-80000/pockleberry.json` (ESPHome manifest). Phrase decided 2026-12-13: **"Pockleberry"**,
the fairy's name on its own. The fairy was renamed from Thistlewick so she says the same
name she hears.

## 1. Why "Pockleberry" and not "Thistlewick"

| Check | "Thistlewick" (dropped) | "Pockleberry" |
|---|---|---|
| Opening sound | "th", the quietest consonant in English; lost at 2 m or under a duvet | "P", a plosive: loud, crisp, survives distance |
| Syllables / length | 3, ~0.5 s | 4 (POCK-ul-ber-ry), ~0.7 s, close to "Hey Jarvis" |
| Sounds like everyday speech | "this'll", "whistle", "thistle", "this week" | nothing whole; "berry" alone is common, so negatives must include "strawberry", "blueberry", "pickle", "pocket" |
| Kids' pronunciation | "fistlewick" | easy; watch for "pottle-berry" and "pockle-bewwy" (add as positives if she says it that way) |

Single-word wake words are less forgiving than the stock two-word phrases, so expect more
training rounds and more of her recordings than "Hey …" would have needed.

## 2. How: on-device vs on the server

| | On-device microWakeWord (recommended) | Stream audio to openWakeWord on the server |
|---|---|---|
| Works on Voice PE? | Yes, the way it's designed | **No.** Current Voice PE firmware only does on-device wake words; community confirms openWakeWord isn't supported |
| Privacy | Mic audio never leaves the device until the wake word | n/a |
| Training | Hard: upstream trainer is "early release", expect a few rounds | n/a |

So it's on-device or nothing. The cost of a custom wake word:

* **Custom firmware.** We "take control" of the Voice PE in the ESPHome Device Builder add-on and
  add the model to its YAML. Updates then come from the Device Builder (we rebuild), not the
  one-click Nabu Casa OTA. Reverting = flash the stock firmware with the official web flasher.
* **No server-side wake word verification.** HA 2026.12's verification (a bigger model on the
  server double-checks the wake word) only knows Okay Nabu / Hey Jarvis / Hey Mycroft, and is
  turned off for the whole device as soon as any custom wake word is installed.
* Until then we stay on stock **Hey Jarvis**. If you want verification meanwhile, it needs
  the Voice PE's *beta* firmware switch plus the HA Labs "Next-generation voice" feature; that's a
  firmware flash, so it's your call.

## 3. Training plan

* Trainer: [OHF-Voice/micro-wake-word](https://github.com/OHF-Voice/micro-wake-word)
  (Apache-2.0, Open Home Foundation, last push 2026-07), in a container on the server using the
  RTX 2060. One-time inbound downloads: Piper sample generator voices and the published negative
  feature sets on Hugging Face (several GB).
* Positives: a few thousand synthetic "Pockleberry"s from Piper (many voices, speeds, pitches),
  **plus 50–100 recordings of her** from training day. Her real voice is the biggest single
  improvement we can make.
* Negatives: published speech/noise/music sets, plus recordings of near-misses
  ("pocket", "pickle", "strawberry", "blueberry", "pockets of berries", "Pottery Barn").
* Tune: probability cutoff and sliding window on her recordings until ≥19/20 wakes at 1–2 m
  with no false wakes during an hour of normal household audio.
* Ship: model + manifest into the Voice PE YAML, keep the stop word, build and flash
  (**asks you first**).

Expect an evening of work and probably two or three training rounds.

## 4. Training day (with her)

About 20 minutes, a laptop or phone recording, the Voice PE in her room.

> **Pockleberry needs to learn your voice!**
>
> Right now Pockleberry only knows how grown-up robots say its name. Today you're going to
> teach it how *you* say it.
>
> **Round 1, "say my name" (5 min).** Say "Pockleberry" when the light on the screen says GO.
> We'll do it 30 times, but every time a bit different:
> * your normal voice, then your sleepy voice, then a whisper-ish voice (not a real whisper)
> * close up, then from your bed, then from the door
> * fast, slow, and with a yawn in the middle (yes, really)
>
> **Round 2, "trick Pockleberry" (5 min).** Now try to *fool* it. Say these, and Pockleberry
> must NOT wake up: "pocket", "pickle", "strawberry", "blueberry", "Hey Jarvis",
> and anything else you can think of that sounds a bit like its name. Every trick you find
> makes it smarter.
>
> **Round 3, the big test (10 min, after training).** Score card: 20 tries from your bed.
> Each time it wakes up, colour in a star. 19 or 20 stars and Pockleberry passes!
> If it misses a lot, we turn its "listening ears" up a notch and try again.
> Then ask it for a story about whatever you want. That's the prize.

### Recording (her and a parent)

Both voices go in as positives: mostly hers (she's the one using it), plus a parent's so it wakes for
them too. Aim for **60–100 takes from her, 30–50 from a parent**, spread over different moods, distances
and times of day. Real takes from the room beat any amount of synthetic speech.

1. Phone voice memo app, one long recording per person per round. Say "Pockleberry", pause a
   full second, say it again. Normal, sleepy, whispery, fast, slow, from the bed, from the door.
2. Get the files onto the dev machine (AirDrop/Drive/cable), then cut them into single takes:
   `python3 scripts/split_takes.py her-1.m4a ~/.cache/storybot-wake/her`
   `python3 scripts/split_takes.py dad-1.m4a ~/.cache/storybot-wake/dad`
3. Trainer (http://<server>:8789) → Samples → Personal → upload the WAVs.
4. Round 2's "trick it" recordings (pocket, pickle, strawberry…) go in as **Negative** samples.

Recordings live only in `/data/storybot/wake` on the server and `~/.cache/storybot-wake` on the dev machine.
The trainer never uses them as cloning references, and its community/GitHub features stay unlinked.

## 5. Flashing (2026-12-16, round 1 model)

The model and manifest are served from the library server (folders without meta.json aren't stories):
`http://<server>:8110/_wake/pockleberry.json` (copied in with `docker cp`; re-copy after a retrain).
The trainer's manifest carries extra keys (`tater_native`, `calibration`, `tater_wake_boundary`) that
ESPHome 2026.12.1 rejects with the misleading "[micro_wake_word] is an invalid option for [<root>]".
Serve a trimmed copy with only type, wake_word, author, website, model, trained_languages, version, micro
(original kept as `_wake/pockleberry.full.json`). Package pinned `@26.11.0`; checked with `esphome config`.

1. Install the **ESPHome Device Builder** add-on (Settings → Add-ons/Apps → store), start it, show in
   sidebar, open it; the Voice PE (`home-assistant-voice-xxxxxx`) shows as discovered → **Take control**.
2. In its YAML, below the generated `packages:` block, add (the package's own models, stop word
   included, stay; ESPHome merges lists by `id`). Also pin the package line to `...home-assistant-voice.yaml@26.11.0`:
   ```yaml
   micro_wake_word:
     models:
       - model: http://<server>:8110/_wake/pockleberry.json
         id: pockleberry
   ```
   Plus, while the package (26.11.0) still pins api/micro_wake_word/voice_assistant to an
   esphome commit that no longer compiles on ESPHome 2026.12.1 (StringRef error in api_connection.cpp):
   ```yaml
   external_components:
     - source: github://esphome/esphome@2026.12.1
       components: [api, micro_wake_word, voice_assistant]
   ```
   The later source wins; full `esphome compile` passed on the dev machine 2026-12-17. Drop it once upstream unpins.
   If the builder can't resolve the server's name, use its IP address.
   Wi-Fi: the generated YAML uses `!secret wifi_ssid`; the Device Builder's secrets pointed at the old
   IoT network, and the first flash moved the Voice PE there. It must be on the network HA and the server are on.
3. Install → Wirelessly. (Flashed 2026-12-17.) Then on the device page set **Wake word** to Pockleberry.
4. Test: 20 tries from her bed (aim ≥19), and an evening of normal household noise for false wakes.
   Misses → record her (section 4) and retrain; false wakes → raise `probability_cutoff` in the manifest.
