"""Pockleberry story service.

Listens on HA's websocket for `storybot_request` events fired by the storybot automation,
writes stories with a local LLM, voices them with Kokoro, saves each one to the library
(one folder per story) and plays it on the Voice PE that asked. Also serves the library
over HTTP so the Voice PE can fetch the audio.

CLI (no HA needed):  python app.py generate "a dragon who is afraid of the dark"
                     python app.py match "the dragon one"
"""
import asyncio, base64, datetime, difflib, functools, http.server, io, itertools, json, os, random, re, socket, subprocess, sys, threading, time, urllib.error, urllib.request, wave
from pathlib import Path

LIBRARY = Path(os.environ.get("LIBRARY", "/library"))
ACT_URL = os.environ.get("ACT_URL", "")  # Chatterbox, for the overnight pass; "" = cast only
REFS = LIBRARY / "_refs"  # per-voice clips Chatterbox copies; "_" so the library skips it
WHISPER = os.environ.get("WHISPER", "whisper:10300")  # checks each acted line says its words
FIRST = Path("/tmp/storybot-first")  # a new story's WAV for its first play; the MP3 is what's kept
PUBLIC_URL = os.environ.get("PUBLIC_URL", "http://storybot.local:8110")
LLM_URL = os.environ.get("LLM_URL", "http://llm-qwen:8080/v1/chat/completions")
LLM_MODEL = os.environ.get("LLM_MODEL", "qwen2.5:7b")
FALLBACK_URL = os.environ.get("LLM_FALLBACK_URL")  # used only if the main model errors or times out
FALLBACK_MODEL = os.environ.get("LLM_FALLBACK_MODEL")
TTS_URL = os.environ.get("TTS_URL", "http://kokoro:8880/v1/audio/speech")
VOICE = os.environ.get("VOICE", "af_heart")
SPEED = float(os.environ.get("SPEED", "0.9"))  # a touch slower than normal speech, for bedtime
PAUSE = 0.4       # seconds of silence after "..." at speed 1; slower voices pause longer
HA_WS = os.environ.get("HA_WS", "ws://homeassistant.local:8123/api/websocket")
HA_URL = HA_WS.replace("ws", "http", 1).removesuffix("/api/websocket")
# Voice PE's own media player -> its Music Assistant player (MA plays music; stories use the first).
VOICE_PE = os.environ.get("VOICE_PE", "home_assistant_voice_xxxxxx")  # the Voice PE's ESPHome node name
MUSIC_PLAYERS = dict(x.split("=") for x in os.environ.get(
    "MUSIC_PLAYERS", f"media_player.{VOICE_PE}_media_player=media_player.{VOICE_PE}").split(","))
# Optional cloud writer. Only an anonymous brief made by the local framer model leaves the house.
REMOTE = os.environ.get("REMOTE", "")  # "", "openai" (any OpenAI-style API, e.g. Gemini) or "claude"
REMOTE_MODEL = os.environ.get("REMOTE_MODEL", "")
OPENAI_URL = os.environ.get("OPENAI_URL", "https://api.openai.com/v1/chat/completions")
OPENAI_KEY = os.environ.get("OPENAI_KEY", "")
FRAMER_URL = os.environ.get("FRAMER_URL", "http://llm-qwen:8080/v1/chat/completions")
FRAMER_MODEL = os.environ.get("FRAMER_MODEL", "qwen2.5:7b")
FRAMER_KEY = os.environ.get("FRAMER_KEY", "")
PROMPT = (Path(__file__).parent / "prompt.txt").read_text()
BRIEF_PROMPT = (Path(__file__).parent / "brief.txt").read_text()
WAITING = (Path(__file__).parent / "waiting.txt").read_text().strip().splitlines()
WAIT_EVERY = 10  # seconds between "still thinking" lines while a story is being made
STOPWORDS = set("a an the story stories again tell me one about that please my of and with to read play".split())


def log(*a):
    print(datetime.datetime.now().strftime("%H:%M:%S"), *a, flush=True)


def post_json(url, body, timeout, key=""):
    headers = {"Content-Type": "application/json", **({"Authorization": f"Bearer {key}"} if key else {})}
    req = urllib.request.Request(url, json.dumps(body).encode(), headers)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


# ---------- writing ----------

def write_story(topic):
    """Return (title, text, seconds, model). Tries the cloud writer (anonymous brief only) if
    configured, then the local model, then the local fallback."""
    if REMOTE:
        try:
            return write_remote(topic)
        except Exception as e:
            log(f"remote writer failed ({e!r})")
        if REMOTE != "claude" and os.environ.get("ANTHROPIC_API_KEY"):  # backup: Claude Opus, as before Gemini
            try:
                return write_remote(topic, "claude")
            except Exception as e:
                log(f"claude backup failed ({e!r})")
        log("writing locally")
    try:
        return (*_write(topic, LLM_URL, LLM_MODEL), LLM_MODEL)
    except Exception as e:
        if not FALLBACK_URL:
            raise
        log(f"{LLM_MODEL} failed ({e!r}); falling back to {FALLBACK_MODEL}")
        return (*_write(topic, FALLBACK_URL, FALLBACK_MODEL), FALLBACK_MODEL)


def story_prompt(prompt=PROMPT):
    return prompt.rstrip() + "\n" + "\n".join(f"{v}: {d}" for v, d in VOICE_MENU.items() if v != VOICE) + "\n"


def _write(topic, url, model):
    """Return (title, text, seconds). One retry if the model ignores the format or runs short."""
    idea = topic.strip() or "(no idea given, choose your own)"
    recent = [x["title"] for x in stories()[:8]]
    if recent:  # gemma loves the name Barnaby; keep her library varied and titles easy to tell apart
        idea += ("\n\nHer recent stories were called: " + "; ".join(recent) +
                 ". Use different character names and a different kind of adventure from those.")
    for attempt in range(2):
        t = time.monotonic()
        out = json.loads(post_json(url, {
            "model": model, "temperature": 0.8, "max_tokens": 1600,
            "messages": [{"role": "system", "content": story_prompt()},
                         {"role": "user", "content": f"Story idea: {idea}"}]}, timeout=300))
        raw = out["choices"][0]["message"]["content"]
        title, text = parse_story(raw)
        if title and len(text.split()) >= 450:
            return title, text, time.monotonic() - t
        log(f"retrying: title={title!r} words={len(text.split())}")
    return title or "A Sleepy Story", text, time.monotonic() - t


def make_brief(request):
    """Ask the local framer for a one-line idea with surnames, schools, places, ages and family details
    dropped (brief.txt). First names stay (swapping them broke the writing). Raises if the
    idea looks wrong, so the caller writes locally."""
    out = json.loads(post_json(FRAMER_URL, {
        "model": FRAMER_MODEL, "temperature": 0, "max_tokens": 200,
        "response_format": {"type": "json_object"},
        "messages": [{"role": "system", "content": BRIEF_PROMPT},
                     {"role": "user", "content": f"Request: {request.strip() or '(none)'}"}]}, 60, FRAMER_KEY))
    return check_brief(json.loads(out["choices"][0]["message"]["content"]))


def check_brief(brief):
    idea = brief["idea"].strip()
    if not 0 < len(idea) <= 200 or re.search(r"[0-9@/:#]", idea):
        raise ValueError(f"brief rejected: {idea!r}")
    return idea


def claude(system, user, max_tokens=4000, model=None):
    import anthropic  # only needed when Claude is used
    r = anthropic.Anthropic(timeout=180, max_retries=1).messages.create(
        model=model or REMOTE_MODEL or "claude-opus-5-5", max_tokens=max_tokens, system=system,
        messages=[{"role": "user", "content": user}], output_config={"effort": "low"})
    if r.stop_reason == "refusal":
        raise RuntimeError("refused")
    return "".join(b.text for b in r.content if b.type == "text")


def cloud(system, user, max_tokens=4000):
    """The cloud writer (REMOTE): Claude, or any OpenAI-style API such as Gemini."""
    if REMOTE == "claude":
        return claude(system, user, max_tokens)
    # Thinking counts against max_tokens here (Gemini thinks ~4k tokens per story and once used all
    # 4000, returning no text), so allow plenty. Thinking level stays at the tested default.
    out = json.loads(post_json(OPENAI_URL, {"model": REMOTE_MODEL or "openai/gpt-5-mini", "max_tokens": 65536,
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]}, 300, OPENAI_KEY))
    return out["choices"][0]["message"]["content"]


def write_remote(request, via=None):
    """via="claude": the Claude Opus backup when REMOTE is another API."""
    idea = make_brief(request)
    log(f"brief: {idea!r}")
    t = time.monotonic()
    if via == "claude":
        title, text = parse_story(claude(story_prompt(), f"Story idea: {idea}", model="claude-opus-5-5"))
    else:
        title, text = parse_story(cloud(story_prompt(), f"Story idea: {idea}"))
    if not title or len(text.split()) < 450:
        raise ValueError(f"remote story unusable: title={title!r} words={len(text.split())}")
    return title, text, time.monotonic() - t, ("claude:claude-opus-5-5" if via == "claude" else f"{REMOTE}:{REMOTE_MODEL or 'default'}")


# ---------- jokes ----------
# Local model only (nothing leaves the house). Remembers recent jokes so she doesn't get repeats.

JOKE_PROMPT = ("You tell one short, clean, silly joke to a 10-year-old girl at bedtime: a riddle, pun, "
               "knock-knock joke or one-liner she would actually get. Nothing mean, gross or scary. "
               "Reply with only the joke as it should be spoken, no emoji, no explanation.")
recent_jokes = []  # ponytail: in memory, so repeats are possible after a restart


def tell_joke(topic=""):
    idea = f"Make it about {topic}." if topic else "Any topic."
    if recent_jokes:
        idea += " Don't repeat any of these: " + " | ".join(recent_jokes[-15:])
    for url, model in ((LLM_URL, LLM_MODEL), (FALLBACK_URL, FALLBACK_MODEL)):
        try:
            out = json.loads(post_json(url, {"model": model, "temperature": 1.0, "max_tokens": 120,
                "messages": [{"role": "system", "content": JOKE_PROMPT}, {"role": "user", "content": idea}]}, 8))
            joke = re.sub(r"[*#_`]+", "", out["choices"][0]["message"]["content"]).strip()
            recent_jokes.append(joke)
            return joke
        except Exception as e:
            log(f"joke from {model} failed: {e!r}")
    return "Why did the teddy bear say no to dessert? Because she was already stuffed!"


# ---------- music ----------
# Local model turns "something calm" / "the sound of rain" into a Music Assistant search; the
# search itself goes to Tidal. Explicit results are skipped.

MUSIC_PROMPT = """You pick music for a 10-year-old girl's bedroom speaker. Turn her request into a search.
Reply with JSON only: {"type": "playlist|album|track|artist", "query": "...", "say": "..."}
- Moods, activities and sounds (calm, sleepy, happy, dance, rain, ocean, white noise): type "playlist",
  query a few plain words that would name such a playlist ("rain sounds", "calm piano for kids").
- A named song: type "track", query "song title artist". A named singer or band: type "artist".
- A named album: type "album".
- Anything not suitable for a child: pick a cheerful kids' playlist instead.
- "say" is what to tell her, 3-12 words, e.g. "Here's some rain for you."
- If she asks for nothing in particular, choose gentle music for kids."""


def ha_api(path, body=None):
    req = urllib.request.Request(f"{HA_URL}{path}", json.dumps(body).encode() if body is not None else None,
                                 {"Authorization": f"Bearer {os.environ['HA_TOKEN']}",
                                  "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.loads(r.read())


@functools.cache
def ma_entry():
    return next(e["entry_id"] for e in ha_api("/api/config/config_entries/entry") if e["domain"] == "music_assistant")


def music_plan(request):
    out = json.loads(post_json(FALLBACK_URL or LLM_URL, {
        "model": FALLBACK_MODEL or LLM_MODEL, "temperature": 0.3, "max_tokens": 100,
        "response_format": {"type": "json_object"},
        "messages": [{"role": "system", "content": MUSIC_PROMPT + (  # the music fairy's own way of talking
            f"\n- {fairy('music')['name']} says it, and is {fairy('music')['style']}" if fairy("music").get("style") else "")},
                     {"role": "user", "content": request.strip() or "(nothing in particular)"}]}, 10))
    plan = json.loads(out["choices"][0]["message"]["content"])
    if plan.get("type") not in ("playlist", "album", "track", "artist") or not plan.get("query"):
        raise ValueError(f"bad music plan {plan}")
    return plan


_library = (0.0, [])


def library_items():
    """Everything in our Music Assistant library as [(kind, item)], refreshed every 10 minutes."""
    global _library
    if time.monotonic() - _library[0] > 600:
        items = []
        for kind in ("album", "playlist", "artist", "track"):
            res = ha_api("/api/services/music_assistant/get_library?return_response", {
                "config_entry_id": ma_entry(), "media_type": kind, "limit": 1000})["service_response"]
            items += [(kind, i) for i in res.get("items", [])]
        _library = (time.monotonic(), items)
    return _library[1]


def find_music(plan, request=""):
    """(item, media_type) to play, or (None, None). Something already in our library whose name
    sounds like what she asked for wins ("rake hands of light" gets Deuter's Reiki album);
    otherwise the first non-explicit Tidal result of the planned type."""
    best, best_score = None, 0.8  # calibration knob: lower = looser library matching
    for q in {plan["query"].lower(), request.lower()} - {""}:
        for kind, i in library_items():
            score = difflib.SequenceMatcher(None, q, i["name"].lower()).ratio()
            if score >= best_score and len(q) >= 6 and not i.get("explicit"):
                best, best_score = (i, kind), score
    if best:
        return best
    res = ha_api("/api/services/music_assistant/search?return_response", {
        "config_entry_id": ma_entry(), "name": plan["query"], "media_type": [plan["type"]],
        "limit": 8})["service_response"]
    item = next((i for i in res.get(plan["type"] + "s", []) if not i.get("explicit")), None)
    return (item, plan["type"]) if item else (None, None)


# ---------- classics ----------
# Curated public-domain tales (classics.json), retold with a light touch (classic.txt), voiced,
# and parked in LIBRARY/_pending/<slug>/ for a grown-up to read. `publish <slug>` shelves it.

PENDING = LIBRARY / "_pending"


def gutenberg_excerpt(book, start):
    """The tale that begins at `start` (a heading or opening words; last match, so the table of
    contents is skipped) and runs to the next ALL-CAPS heading or the end of the book."""
    url = f"https://www.gutenberg.org/cache/epub/{book}/pg{book}.txt"
    lines = urllib.request.urlopen(url, timeout=60).read().decode("utf-8-sig").splitlines()
    i = [n for n, l in enumerate(lines) if l.strip() == start or l.strip().startswith(start)][-1]
    first = i + 1 if lines[i].strip() == start else i  # drop a heading, keep opening words
    end = next((n for n in range(i + 3, len(lines)) if re.fullmatch(r"[A-Z][A-Z ,'\-]{5,}", lines[n].strip())
                or lines[n].startswith("*** END")), len(lines))
    text = "\n".join(l for l in lines[first:end] if "[Illustration" not in l)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def import_classic(slug):
    """Retell a classic with the cloud writer, which also tags who says what (classic.txt), and voice
    it with the cast. Parked in _pending/ for a grown-up to read first."""
    c = next(c for c in json.loads((Path(__file__).parent / "classics.json").read_text()) if c["slug"] == slug)
    original = gutenberg_excerpt(c["gutenberg"], c["start"])
    t = time.monotonic()
    _, text = parse_story(cloud(story_prompt((Path(__file__).parent / "classic.txt").read_text()),
                                f"Title: {c['title']}\nBy {c['author']}\n\n{original}", 8000))
    text, cast = split_script(text)
    t_llm = time.monotonic() - t
    d = PENDING / f"classic-{slug}"
    d.mkdir(parents=True, exist_ok=True)
    FIRST.mkdir(exist_ok=True)
    wav = FIRST / f"{d.name}.wav"
    wav.write_bytes(voice_cast(text, cast, VOICE))
    to_mp3(wav, d / "story.mp3")
    wav.unlink()
    (d / "original.txt").write_text(original + "\n")
    (d / "story.txt").write_text(f"{c['title']}\n\n{text}\n")
    (d / "meta.json").write_text(json.dumps({
        "title": c["title"], "kind": "classic", "author": c["author"], "request": c.get("aka", ""),
        "source": f"Project Gutenberg #{c['gutenberg']}, retold lightly",
        "created": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
        "words": len(text.split()), "original_words": len(original.split()),
        "model": f"{REMOTE}:{REMOTE_MODEL or 'default'}", "voice": VOICE, "llm_seconds": round(t_llm, 1),
        **({"cast": {"narrator": VOICE, **cast["characters"]}, "speakers": cast["speakers"]} if cast else {})},
        indent=2) + "\n")
    return d


def parse_story(raw):
    raw = re.sub(r"[*#`]+", "", raw).strip()  # not "_": voice ids like bf_lily have one
    m = re.match(r"\s*title\s*:\s*(.+?)\s*\n(.*)", raw, re.I | re.S)
    if not m:
        return None, raw
    title = m.group(1).strip().strip('"“”').rstrip(".")
    paras = [re.sub(r"\s+", " ", p).strip() for p in re.split(r"\n\s*\n", m.group(2))]
    return title, "\n\n".join(p for p in paras if p)


# ---------- character voices ----------
# Re-voice a saved story: narration keeps the narrator's voice, each speaking character gets its
# own. Dialogue is found in code (text in double quotes), so the words never change; the local
# model only says who speaks each quote and picks a voice per character. Local, because her
# stories contain her real names.

# ponytail: descriptions are first guesses from Kokoro's voice names; listen and retune.
# Made voices: a Kokoro voice plus its own speed and an ffmpeg effect (pitch, echo), reusable in any
# story. The effect goes on after Kokoro or Chatterbox, so an acted dragon still rumbles.
# "act": False keeps a voice on Kokoro overnight too: the ghost works because Kokoro is understated.
MADE = {
    "dragon": {"base": "am_onyx", "speed": 0.8, "fx": "rubberband=pitch=0.65,tremolo=f=28:d=0.5,aecho=0.8:0.6:70:0.3",
               "about": "huge ancient dragon, deep and rumbling"},
    "djinn": {"base": "am_adam", "fx": "rubberband=pitch=0.85,aecho=0.8:0.85:90|180:0.35|0.2",
              "about": "booming magical spirit: genie, djinn, a voice from the sky"},
    "giant": {"base": "am_onyx", "speed": 0.85, "fx": "rubberband=pitch=0.68",
              "about": "enormous giant or troll, slow and huge"},
    "mouse": {"base": "am_puck", "fx": "rubberband=pitch=1.4", "about": "tiny squeaky creature: mouse, beetle, sprite"},
    "fiddlewink": {"base": "am_puck", "speed": 1.12, "fx": "rubberband=pitch=1.22", "act": False,
                   "about": "Fiddlewink the music fairy: flamboyant, sparkly showman"},
    "dawnwhistle": {"base": "bf_isabella", "fx": "rubberband=pitch=1.35", "act": False,
                    "about": "Dawnwhistle the alarm fairy: tiny, bright and high"},
    "ghost": {"base": "af_nicole", "fx": "aecho=0.8:0.9:220|440:0.4|0.25,tremolo=f=5:d=0.25", "act": False,
              "about": "friendly ghost, wobbly and echoing"},
}


def effect(pcm, voice):
    fx = MADE.get(voice, {}).get("fx")
    if not fx or not pcm:
        return pcm
    return subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-f", "s16le", "-ar", "24000", "-ac", "1", "-i", "-",
                           "-af", fx + ",alimiter=limit=0.8",  # an echo on a shout clipped
                           "-f", "s16le", "-ar", "24000", "-ac", "1", "-"],
                          input=pcm, capture_output=True, check=True, timeout=120).stdout


VOICE_MENU = {
    "bf_lily": "young British girl, light and bright",
    "af_sky": "young American girl, bright and quick",
    "af_nicole": "soft, breathy, gentle woman",
    "af_bella": "warm young woman",
    "bf_emma": "kind British woman, motherly",
    "af_nova": "clear, cheerful woman",
    "am_puck": "playful, cheeky voice for small mischievous creatures",
    "am_echo": "light young man",
    "am_adam": "deep American man",
    "am_onyx": "very deep, slow man, for big gentle creatures",
    "am_santa": "jolly old man, a grandpa",
    "bm_george": "old British gentleman, wise",
    "bm_lewis": "gruff British man",
    "bm_daniel": "calm British man",
    **{v: m["about"] for v, m in MADE.items()},
}
QUOTE = re.compile(r"“[^”]+”|\"[^\"]+\"")
# Older books quote with single marks, which are also apostrophes: a quote opens before a letter
# but not after one ("don't" never opens) and closes before a non-letter.
# ponytail: plural possessives ("the rabbits' tea") can end a quote early; rare at bedtime.
SINGLE_QUOTE = re.compile(r"(?<![\w])['‘](?=\w).+?(?<=[\w.,!?;:—-])['’](?!\w)")


def segments(text):
    """[(is_quote, text)] covering the whole story in order."""
    out, last = [], 0
    for m in (QUOTE if QUOTE.search(text) else SINGLE_QUOTE).finditer(text):
        if m.start() > last:
            out.append((False, text[last:m.start()]))
        out.append((True, m.group()))
        last = m.end()
    return out + ([(False, text[last:])] if last < len(text) else [])


TAG = re.compile(r"\{([^{}]{1,40})\}\s*(?=[“\"])")


# The writer marks how big a line is: {Pip!} shouted or thrilled, {Pip~} whispered or sleepy, {Pip}
# in between. The mark stays on the speaker in meta.json; Chatterbox turns it into "exaggeration".
MOODS = {"!": 1.6, "": 1.0, "~": 0.5}


def who(speaker):
    return speaker.rstrip("!~")


def split_script(text):
    """Writer's marked-up story -> (clean text, cast or None). The writer puts {Name} before each
    quote and ends with "Cast: Name=voice; ...". cast is None if the markup doesn't add up, and
    the story is then voiced with the narrator alone."""
    m = re.search(r"\n\s*cast\s*:\s*(.*)\s*$", text, re.I)
    chars = dict(kv.split("=", 1) for kv in re.split(r"\s*;\s*", m.group(1).strip()) if "=" in kv) if m else {}
    chars = {k.strip(): v.strip().rstrip(".") for k, v in chars.items()}
    body = text[:m.start()] if m else text
    # An untagged quote is the same speaker carrying on ({Pip}"Hi," said Pip, "it's me.");
    # it takes the last speaker in its paragraph.
    speakers, untagged = [], 0
    for para in body.split("\n\n"):
        last = None
        for m in re.finditer(r"(?:\{([^{}]{1,40})\}\s*)?(“[^”]+”|\"[^\"]+\")", para):
            last = (m.group(1) or "").strip() or last
            untagged += last is None
            speakers.append(last)
    clean = TAG.sub("", body).strip()
    cast = {"characters": chars, "speakers": speakers}
    quotes = sum(q for q, _ in segments(clean))
    named = bool(chars)
    chars.setdefault("Narrator", VOICE)  # a sign, or a line everyone says together
    ok = quotes and not untagged and len(speakers) == quotes and all(
        chars.get(who(s)) in VOICE_MENU or who(s) == "Narrator" for s in speakers)
    if named and not ok:
        log(f"script doesn't add up: {quotes} quotes, {len(speakers)} speakers, {untagged} untagged, cast {chars}")
    return clean, cast if ok else None


# Kokoro reads [word](/IPA/) as written; for words it gets wrong ("Humph" came out "Hempf").
PRONOUNCE = {"humph": "hˈʌmf", "shh": "ʃʃʃʃʃʃʃʃ"}


def speak(text, voice):
    """Kokoro PCM (24 kHz mono 16-bit) for one voice, with a real pause after every "..."; Kokoro
    alone barely pauses there. Uses Kokoro-FastAPI's word timings, which keep punctuation on words."""
    made = MADE.get(voice, {})
    speed = made.get("speed", SPEED)
    out = json.loads(post_json(TTS_URL.replace("/v1/audio/speech", "/dev/captioned_speech"), {
        "model": "kokoro", "voice": made.get("base", voice), "speed": speed, "input": re.sub(
            r"\b(" + "|".join(PRONOUNCE) + r")\b", lambda m: f"[{m[1]}](/{PRONOUNCE[m[1].lower()]}/)", text, flags=re.I), "response_format": "pcm",
        "stream": False, "return_timestamps": True}, 300))
    pcm, gap = base64.b64decode(out["audio"]), b"\0\0" * int(24000 * PAUSE / speed)
    parts, last = [], 0
    for w in out.get("timestamps") or []:
        if w["word"].endswith(("...", "…")):
            cut = min(int(w["end_time"] * 24000) * 2, len(pcm))
            parts += [pcm[last:cut], gap]
            last = cut
    return b"".join(parts) + pcm[last:]


REF_TEXT = ("Once, long ago, at the very edge of the old forest, there was a little cottage with a crooked "
            "chimney. Every evening the smoke curled up into the sky, and everyone nearby knew that supper was ready.")


def act(text, voice, mood=""):
    """A character's line through Chatterbox, played big ("for kids... not going for subtlety"),
    as big as the writer's mood mark says, copying that Kokoro voice from a reference clip. Overnight only (see improve), so a
    failure raises: the story keeps its Kokoro read and is tried again the next night."""
    ref = REFS / f"{voice}.wav"
    if not ref.exists():
        REFS.mkdir(exist_ok=True)
        buf = io.BytesIO()
        with wave.open(buf, "wb") as w:
            w.setnchannels(1); w.setsampwidth(2); w.setframerate(24000); w.writeframes(speak(REF_TEXT, voice))
        ref.write_bytes(buf.getvalue())
    # ponytail: one request per run; Chatterbox stops near 40 s, far longer than a run of dialogue
    found = re.findall(r"[A-Za-z']+", text)
    if len(found) < 4 or {w.lower() for w in found} & set(PRONOUNCE):
        # Chatterbox garbles one-to-three-word lines whatever the spelling, and has no phonetic
        # input: it read "I'll humph him" as "I'll hump him" about half the time
        return speak(text, voice)
    body = {"text": text, "ref": base64.b64encode(ref.read_bytes()).decode(), "exaggeration": MOODS[mood]}
    for _ in range(3):  # Chatterbox garbles some lines, short ones most ("Humph!" came out "Dude, I'm gonna")
        pcm = post_json(ACT_URL, body, 600)
        if says(pcm, text):
            return pcm
    log(f"acting kept garbling {text!r}; Kokoro reads it")
    return speak(text, voice)


def close(text, heard):
    """Letters, not words, so "Humph" heard as "Hmph" still counts."""
    norm = lambda t: " ".join(re.findall(r"[a-z0-9]+", t.lower()))
    return difflib.SequenceMatcher(None, norm(text), norm(heard)).ratio() >= 0.75


def says(pcm, text):
    """Does Whisper hear (most of) the right words in this 24 kHz PCM?"""
    host, port = WHISPER.split(":")
    fmt = {"rate": 24000, "width": 2, "channels": 1}
    with socket.create_connection((host, int(port)), timeout=60) as s:
        def ev(t, data, payload=b""):
            h = {"type": t, "data": data, **({"payload_length": len(payload)} if payload else {})}
            s.sendall(json.dumps(h).encode() + b"\n" + payload)
        ev("transcribe", {"language": "en"}); ev("audio-start", fmt)
        for i in range(0, len(pcm), 9600):
            ev("audio-chunk", fmt, pcm[i:i + 9600])
        ev("audio-stop", {})
        f = s.makefile("rb")
        while True:
            h = json.loads(f.readline())
            extra = f.read(h["data_length"]) if h.get("data_length") else b""
            if h["type"] == "transcript":
                heard = (h.get("data") or json.loads(extra))["text"]
                break
    ok = close(text, heard)
    ok or log(f"acted {text!r} came out {heard!r}")
    return ok


def voice_cast(text, cast, narrator, acting=False):
    """WAV bytes: each run of same-voice text voiced in turn, joined with a short breath between.
    Raw PCM is joined, not MP3s, which glitch at every seam. cast None = narrator reads it all.
    acting: characters' lines through Chatterbox (overnight); otherwise all Kokoro (bedtime, fast)."""
    runs, speakers = [], iter(cast["speakers"] if cast else [])
    for is_q, t in segments(text):
        s = next(speakers) if is_q and cast else ""
        v, mood = (cast["characters"][who(s)], s[len(who(s)):]) if s else (narrator, "")
        if runs and runs[-1][:2] == [v, mood]:
            runs[-1][2] += t
        else:
            runs.append([v, mood, t])
    breath = b"\0\0" * (24000 * 15 // 100)  # 0.15 s
    acted = lambda v: acting and v != narrator and MADE.get(v, {}).get("act", True)
    pcm = breath.join(effect(act(t.strip(), v, m) if acted(v) else speak(t.strip(), v), v)
                      for v, m, t in runs if t.strip())
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(24000); w.writeframes(pcm)
    return buf.getvalue()


def improve(dirname):
    """Overnight pass (the plan: a new story is read fast at bedtime and improved overnight for its next
    listen): act the characters' lines and replace story.mp3. The first read is kept as story-plain.mp3.
    Stories with dialogue but no stored cast are skipped until someone casts them by hand.
    Later improvements go here too."""
    d = LIBRARY / dirname
    meta = json.loads((d / "meta.json").read_text())
    if meta.get("improved"):
        return "already improved", 0
    text = (d / "story.txt").read_text().split("\n", 2)[2]  # drop the title line
    narrator, t = meta.get("voice") or VOICE, time.monotonic()
    if meta.get("speakers"):
        cast = {"characters": {"Narrator": narrator, **{k: v for k, v in meta["cast"].items() if k != "narrator"}},
                "speakers": meta["speakers"]}
    elif any(q for q, _ in segments(text)):
        return "needs casting by hand (meta.json speakers)", 0
    else:
        cast = None
    if cast:
        wav = FIRST / f"{Path(dirname).name}.wav"  # dirname may be _pending/<slug>
        FIRST.mkdir(exist_ok=True)
        wav.write_bytes(voice_cast(text, cast, narrator, acting=bool(ACT_URL)))
        if not (d / "story-plain.mp3").exists():
            os.replace(d / "story.mp3", d / "story-plain.mp3")
        to_mp3(wav, d / "story.mp3")
        wav.unlink()
        meta["cast"] = {"narrator": narrator, **{k: v for k, v in cast["characters"].items() if k != "Narrator"}}
        meta["speakers"] = cast["speakers"]
    meta["improved"] = datetime.date.today().isoformat()
    (d / "meta.json").write_text(json.dumps(meta, indent=2) + "\n")
    return meta.get("cast", "no dialogue"), round(time.monotonic() - t, 1)


def wait_for_actor(seconds=600):
    """Chatterbox takes a while to load after the nightly start; anything but a refused connection means up."""
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        try:
            urllib.request.urlopen(ACT_URL, timeout=5)
            return True
        except urllib.error.HTTPError:
            return True  # it only answers POST: a 501 means it's listening
        except OSError:
            time.sleep(10)
    return False


# ---------- library ----------

def slugify(s):
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")[:60] or "story"


def save(title, text, audio, meta, name="story.mp3"):
    """audio None: the caller writes it (see to_mp3)."""
    d = LIBRARY / f"{datetime.date.today().isoformat()}-{slugify(title)}"
    n = 2
    while d.exists():
        d = d.with_name(f"{d.name.rsplit('--', 1)[0]}--{n}"); n += 1
    d.mkdir(parents=True)
    (d / "story.txt").write_text(f"{title}\n\n{text}\n")
    if audio is not None:
        (d / name).write_bytes(audio)
    (d / "meta.json").write_text(json.dumps({"title": title, **meta}, indent=2) + "\n")
    return d


def stories():
    """Newest first. A story is any folder with meta.json + its audio (hand-added ones count)."""
    out = []
    for m in LIBRARY.glob("*/meta.json"):
        if (m.parent / "story.mp3").exists():
            meta = json.loads(m.read_text())
            out.append({**meta, "dir": m.parent.name})
    return sorted(out, key=lambda s: s.get("created", ""), reverse=True)


def words(s):
    return {w for w in re.findall(r"[a-z0-9']+", s.lower()) if w not in STOPWORDS}


def matches(query, items=None, threshold=0.5):
    """Stories that fit a spoken description, best first. Title words count most, then the
    original request (so 'the one about Biscuit' works), then fuzzy spelling."""
    items = stories() if items is None else items
    q = words(query)
    scored = []
    for s in items if q else []:
        tw, rw = words(s["title"]), words(s.get("request", ""))
        hits = sum(1.0 if w in tw else 0.7 if w in rw else
                   0.6 * max((difflib.SequenceMatcher(None, w, x).ratio() for x in tw), default=0) for w in q)
        if hits / len(q) >= threshold:
            scored.append((hits / len(q), s))
    return [s for _, s in sorted(scored, key=lambda x: -x[0])]  # stable: ties keep newest first


def match(query, items=None):
    return next(iter(matches(query, items)), None)


# "a story about X" picks an existing one only on a solid hit: every word must be in a title or an earlier request.
ABOUT_THRESHOLD = 0.7


def spoken_list(items):
    titles = [s["title"] for s in items]
    if not titles:
        return "You don't have any stories yet. Ask me to tell you one!"
    if len(titles) == 1:
        return f"You have one story: {titles[0]}."
    shown = titles[:10]
    tail = f", and {len(titles) - 10} more" if len(titles) > 10 else ""
    return f"You have {len(titles)} stories. The newest are: " + ", ".join(shown[:-1]) + f", and {shown[-1]}{tail}."


def url_for(s):
    return f"{PUBLIC_URL}/{s['dir']}/story.mp3"


def to_mp3(wav, mp3):
    """WAV file -> MP3 file; written aside and renamed, so a half-made MP3 is never served."""
    tmp = mp3.with_suffix(".part.mp3")
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", str(wav), "-b:a", "96k", str(tmp)],
                   check=True, timeout=600)
    os.replace(tmp, mp3)


# ---------- Home Assistant ----------

class HA:
    def __init__(self, ws):
        self.ws, self.n, self.lock = ws, 100, asyncio.Lock()

    async def send(self, msg):
        async with self.lock:
            self.n += 1
            await self.ws.send(json.dumps({"id": self.n, **msg}))

    async def call(self, domain, service, data=None, target=None):
        await self.send({"type": "call_service", "domain": domain, "service": service,
                         "service_data": data or {}, **({"target": target} if target else {})})

    async def reply(self, rid, speech):
        await asyncio.sleep(0.3)  # HA fires the request, then starts wait_for_trigger; don't answer before it listens
        await self.send({"type": "fire_event", "event_type": "storybot_reply",
                         "event_data": {"request_id": rid, "speech": speech}})

    async def play(self, player, s, url=None):  # keeps whatever volume the device is already at
        url = url or url_for(s)
        if not player:
            await self.call("persistent_notification", "create",
                            {"title": "Pockleberry", "message": f"Story ready: {s['title']}\n{url_for(s)}"})
            return
        await self.call("media_player", "play_media", {"media_content_id": url, "media_content_type": "music"},
                        {"entity_id": player})


class Service:
    def __init__(self):
        self.generation = {}  # player -> counter; 'stop' bumps it so a story still being written won't start
        self.writing = asyncio.Lock()  # one story at a time; the GPU is shared with email triage
        self.ha = None  # the live HA connection, for the fallback agent

    async def handle(self, ha, d):
        kind, player, rid = d.get("kind"), d.get("player") or None, d.get("request_id")
        topic = d.get("topic") or ""
        # Three paths, chosen by her words: "an old story" always plays one she has, "a new story"
        # always writes, plain "a story" flips a coin between the two.
        # ponytail: random picks may repeat; track last-played if she notices
        pick, say = None, None
        if kind in ("story", "old"):
            pool = matches(topic, threshold=ABOUT_THRESHOLD) if topic else stories()
            if kind == "old" and topic and not pool:  # looser match (a misheard word), else write one
                pool = matches(topic)
            if kind == "story" and random.random() < 0.5:  # ponytail: 50/50; weight it if she wants more new ones
                pool = []
            pick = random.choice(pool) if pool else None
            if kind == "story":
                say = "Here's {title}. If you'd like a brand new one, ask me for a new story."
        if pick:
            await self.play_saved(ha, rid, player, pick, say)
        elif kind in ("story", "new", "old"):
            await ha.reply(rid, "I'm sorry, I don't have an old story like that, so I'll write you a new one. "
                           "It will be ready in a minute." if kind == "old" else
                           "Okay, let me think of a good one. It will be ready in a minute.")
            gen = self.generation[player] = self.generation.get(player, 0) + 1
            asyncio.create_task(self.tell(ha, topic, player, d.get("satellite"), gen))
        elif kind in ("replay", "classic"):
            classics = [s for s in stories() if s.get("kind") == "classic"]
            s = match(d.get("query") or "") if kind == "replay" else random.choice(classics) if classics else None
            if s:
                await self.play_saved(ha, rid, player, s)
            else:
                await ha.reply(rid, "Hmm, I couldn't find that story. You can ask me what stories you have.")
        elif kind == "music":
            if re.search(r"\bstor(y|ies)\b", topic):  # "play the fox story" is a story, not a song
                d["query"] = re.sub(r"\bstor(y|ies)\b", "", topic)
                return await self.handle(ha, {**d, "kind": "replay"})
            try:
                plan = await asyncio.to_thread(music_plan, topic)
                item, media_type = await asyncio.to_thread(find_music, plan, topic)
            except Exception as e:
                log("music failed:", repr(e))
                plan, item, media_type = None, None, None
            log(f"music: {topic!r} -> {plan} -> {item and (item['name'], item['uri'])}")
            ma_player = MUSIC_PLAYERS.get(player or "")
            if not item:
                await ha.reply(rid, await voiced(ha, d.get("satellite"), "music", "Hmm, I couldn't find music like that. Try asking another way."))
            elif not ma_player:
                await ha.reply(rid, await voiced(ha, d.get("satellite"), "music", f"I found {item['name']}, but I can only play music on the story speaker."))
            else:
                self.generation[player] = self.generation.get(player, 0) + 1  # a story still being written won't cut in
                await ha.reply(rid, await voiced(ha, d.get("satellite"), "music", plan.get("say") or f"Here's {item['name']}."))
                await asyncio.sleep(2)
                await ha.call("music_assistant", "play_media",
                              {"media_id": item["uri"], "media_type": media_type, "enqueue": "replace",
                               "radio_mode": media_type in ("track", "artist")}, {"entity_id": ma_player})
        elif kind == "joke":
            await ha.reply(rid, await asyncio.to_thread(tell_joke, topic))
        elif kind == "list":
            mine = [s for s in stories() if s.get("kind") != "classic"]
            n = len(stories()) - len(mine)
            await ha.reply(rid, spoken_list(mine) + (f" I also know {n} fairy tales." if n else ""))
        elif kind == "fairytales":
            titles = [s["title"] for s in stories() if s.get("kind") == "classic"]
            await ha.reply(rid, "I know " + ", ".join(titles[:-1]) + f", and {titles[-1]}." if len(titles) > 1
                           else f"I know {titles[0]}." if titles else "I don't know any fairy tales yet.")
        elif kind in ("alarm_set", "alarm_cancel", "alarm_list"):
            said = await asyncio.to_thread(alarm_command, kind, d.get("topic") or "", d.get("satellite"))
            await ha.reply(rid, await voiced(ha, d.get("satellite"), "alarms", said))
        elif kind == "stop":
            self.generation[player] = self.generation.get(player, 0) + 1
            if MUSIC_PLAYERS.get(player or ""):
                await ha.call("media_player", "media_stop", None, {"entity_id": MUSIC_PLAYERS[player]})

    async def play_saved(self, ha, rid, player, s, say=None):
        say = (say or "Here's {title}.").format(title=s["title"])
        await ha.reply(rid, say)
        self.generation[player] = self.generation.get(player, 0) + 1
        await asyncio.sleep(1 + len(say) / 15)  # ponytail: guessed speaking time; wait on satellite state if it clips
        await ha.play(player, s)

    async def keep_her_company(self, ha, satellite, player, gen):
        """Every WAIT_EVERY seconds while a story is made, a different fun "still thinking" line."""
        lines = random.sample(WAITING, len(WAITING))
        for line in itertools.cycle(lines):
            await asyncio.sleep(WAIT_EVERY)
            if self.generation.get(player) != gen:  # stopped or superseded: be quiet
                return
            await ha.call("assist_satellite", "announce", {"message": line, "preannounce": False},
                          {"entity_id": satellite})

    async def tell(self, ha, topic, player, satellite, gen):
        company = asyncio.create_task(self.keep_her_company(ha, satellite, player, gen)) if satellite else None
        try:
            async with self.writing:
                title, text, t_llm, model = await asyncio.to_thread(write_story, topic)
                text, cast = split_script(text)
                t = time.monotonic()
                # character voices when the writer cast it; real pauses either way
                audio = await asyncio.to_thread(voice_cast, text, cast, VOICE)
                t_tts = time.monotonic() - t
            d = save(title, text, None, {  # audio goes to FIRST as a WAV; the MP3 follows
                "created": datetime.datetime.now().astimezone().isoformat(timespec="seconds"), "request": topic,
                "words": len(text.split()), "model": model, "voice": VOICE,
                "llm_seconds": round(t_llm, 1), "tts_seconds": round(t_tts, 1),
                **({"cast": {"narrator": VOICE, **cast["characters"]}, "speakers": cast["speakers"]} if cast else {})}, None)
            FIRST.mkdir(exist_ok=True)
            wav = FIRST / f"{d.name}.wav"
            wav.write_bytes(audio)
            mp3_job = asyncio.create_task(asyncio.to_thread(to_mp3, wav, d / "story.mp3"))  # don't wait
            mp3_job.add_done_callback(lambda t: t.exception() and log("mp3 failed:", repr(t.exception())))
            log(f"saved {d.name}: {len(text.split())} words, llm {t_llm:.0f}s, tts {t_tts:.0f}s")
            if company:
                company.cancel()  # quiet before the story starts
            if self.generation.get(player) == gen:
                await ha.play(player, {"title": title, "dir": d.name}, f"{PUBLIC_URL}/_first/{wav.name}")
            else:
                log("not playing: stopped or superseded while writing")
        except Exception as e:  # never leave her in silence without a word
            if company:
                company.cancel()
            log("story failed:", repr(e))
            if satellite and self.generation.get(player) == gen:
                await ha.call("assist_satellite", "announce",
                              {"message": "Oh no, my story book got stuck. Please ask me again in a moment.",
                               "preannounce": False}, {"entity_id": satellite})


# ---------- fairies: each skill can answer in its own fairy's voice (fairies.json) ----------
FAIRIES = json.loads(Path(os.environ.get("FAIRIES", Path(__file__).with_name("fairies.json"))).read_text())["fairies"]


def fairy(skill):
    return next((f for f in FAIRIES if skill in f.get("skills", [])), FAIRIES[0])


async def voiced(ha, satellite, skill, text):
    """What to hand HA as the spoken reply. The host fairy speaks through HA's own TTS; any other fairy
    is voiced here and announced on the Voice PE just after the pipeline ends, and HA gets "" (an
    empty reply skips HA's TTS)."""
    f = fairy(skill)
    if f is FAIRIES[0] or not satellite or not ha or not text:
        return text
    try:
        wav = await asyncio.to_thread(voice_cast, text, None, f["voice"])
    except Exception as e:
        log(f"{f['name']} couldn't speak, the host will:", repr(e))
        return text
    FIRST.mkdir(exist_ok=True)
    path = FIRST / f"say-{f['name'].lower().replace(' ', '-')}-{time.time_ns()}.wav"  # ponytail: never pruned; tiny
    path.write_bytes(wav)

    async def later():
        await asyncio.sleep(1.5)  # after the pipeline's own (now silent) reply
        await ha.call("assist_satellite", "announce", {"media_id": f"{PUBLIC_URL}/_first/{path.name}", "preannounce": False},
                      {"entity_id": satellite})
    asyncio.create_task(later())
    return ""


# ---------- alarms ----------
# Alarms are stored and rung on the Voice PE (github.com/devonjones/pockleberry-alarms); the device
# only knows hour, minute, a weekday bitmask (Sunday = 1 ... Saturday = 64) or one date. Everything
# about what she said is worked out here, then sent through HA to the device and read back.

DAY_BITS = {"sun": 1, "mon": 2, "tue": 4, "wed": 8, "thu": 16, "fri": 32, "sat": 64}
DAY_RE = r"\b(sun|mon|tue|wed|thu|fri|sat)[a-z]*\b"
NUM_WORDS = {w: n for n, w in enumerate("zero one two three four five six seven eight nine ten eleven twelve".split())}
NUM_WORDS.update({"fifteen": 15, "thirty": 30, "forty five": 45, "forty-five": 45, "o'clock": 0})
DAY_NAMES = ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"]


def parse_alarm(text, now=None):
    """'every Thursday at 5', 'Wednesday at 5:30 pm', 'school days at 7', 'tomorrow at 6' ->
    {hour, minute, days, date} or None if no time was heard. A bare hour is morning (it's an alarm)."""
    now = now or datetime.datetime.now()
    t = " " + text.lower().replace(".", "").replace("-", " ") + " "
    for w, n in sorted(NUM_WORDS.items(), key=lambda x: -len(x[0])):
        t = re.sub(rf"\b{w}\b", str(n), t)
    if "noon" in t:
        hour, minute = 12, 0
    elif "midnight" in t:
        hour, minute = 0, 0
    else:
        m = re.search(r"(?<![\d:])(\d{1,2})(?::(\d{2})|\s+(\d{2})(?!\d))?\s*(am|a m|pm|p m)?(?![\d:])", t)
        if not m:
            return None
        hour, minute = int(m[1]), int(m[2] or m[3] or 0)
        half = m[4] or ("pm" if re.search(r"\b(evening|afternoon|tonight|at night)\b", t) else "")
        if half.startswith("p") and hour < 12:
            hour += 12
        elif half.startswith("a") and hour == 12:
            hour = 0
        if hour > 23 or minute > 59:
            return None
    days = 0
    if re.search(r"\b(every ?day|daily|each day)\b", t):
        days = 127
    elif re.search(r"\b(week ?days?|school (days?|mornings?|nights?))\b", t):
        days = 62
    elif re.search(r"\bweekends?\b", t):
        days = 65
    named = [DAY_BITS[d] for d in re.findall(DAY_RE, t)]
    repeat = bool(re.search(r"\b(every|each|from now on|moving forward|going forward)\b", t)) or \
        bool(re.search(r"\b(sun|mon|tues|wednes|thurs|fri|satur)days\b|\bon (sun|mon|tue|wed|thu|fri|sat)[a-z]*s\b", t))
    if named and not days:
        if repeat:
            days = sum(set(named))
        else:  # the next such day (today if the time is still ahead)
            want = {b.bit_length() - 1 for b in named}  # 0 = Sunday
            for ahead in range(8):
                d = now + datetime.timedelta(days=ahead)
                if (d.isoweekday() % 7) in want and (ahead or (hour, minute) > (now.hour, now.minute)):
                    return {"hour": hour, "minute": minute, "days": 0, "date": d.date().isoformat()}
    if days:
        return {"hour": hour, "minute": minute, "days": days, "date": ""}
    if "tomorrow" in t:
        date = now.date() + datetime.timedelta(days=1)
    else:  # next time the clock shows it
        date = now.date() + datetime.timedelta(days=0 if (hour, minute) > (now.hour, now.minute) else 1)
    return {"hour": hour, "minute": minute, "days": 0, "date": date.isoformat()}


def spoken_time(h, m):
    """'7 in the morning', '5:30 in the evening', 'noon': Kokoro can't say AM/PM."""
    if (h, m) == (12, 0):
        return "noon"
    if (h, m) == (0, 0):
        return "midnight"
    part = "in the morning" if 3 <= h < 12 else "in the afternoon" if 12 <= h < 17 else \
        "in the evening" if 17 <= h < 21 else "at night"
    return f"{h % 12 or 12}{f':{m:02d}' if m else ''} {part}"


def describe_alarm(a, now=None):
    now = now or datetime.datetime.now()
    h, m = a["hour"] if "hour" in a else a["h"], a["minute"] if "minute" in a else a["m"]
    days, date = a.get("days", a.get("d", 0)), a.get("date") or a.get("o") or ""
    when = spoken_time(h, m)
    if days == 127:
        return f"{when} every day"
    if days == 62:
        return f"{when} on school days"
    if days == 65:
        return f"{when} on weekends"
    if days:
        names = [DAY_NAMES[i] + "s" for i in range(7) if days & (1 << i)]
        return f"{when} on " + (" and ".join(names) if len(names) < 3 else ", ".join(names[:-1]) + " and " + names[-1])
    d = datetime.date.fromisoformat(date)
    ahead = (d - now.date()).days
    return f"{when} " + ("today" if ahead == 0 else "tomorrow" if ahead == 1 else f"on {DAY_NAMES[d.isoweekday() % 7]}" if ahead < 7 else f"on {d:%B %-d}")


def alarm_device(satellite):
    """ESPHome node name for the Voice PE that heard it (text requests: the bedroom one)."""
    # ponytail: Voice PE entity naming; one Voice PE today
    m = re.match(r"assist_satellite\.(.+)_assist_satellite$", satellite or "")
    return m[1] if m else VOICE_PE


def device_alarms(node):
    out = ha_api(f"/api/services/esphome/{node}_alarm_list?return_response", {})
    r = out.get("service_response", out)
    return (r.get("alarms") if isinstance(r, dict) else None) or []


def alarm_command(kind, text, satellite):
    node = alarm_device(satellite)
    try:
        if kind == "alarm_list":
            alarms = device_alarms(node)
            return ("Your alarms: " + ", ".join(describe_alarm(a) for a in alarms) + ".") if alarms else "You don't have any alarms."
        want = parse_alarm(text)
        if kind == "alarm_set":
            if not want:
                return "What time should I wake you up?"
            ha_api(f"/api/services/esphome/{node}_alarm_set", {**want, "label": ""})
            got = device_alarms(node)
            ok = any((a.get("h"), a.get("m"), a.get("d", 0), a.get("o", "")) ==
                     (want["hour"], want["minute"], want["days"], want["date"]) for a in got)
            return f"Okay, alarm set for {describe_alarm(want)}." if ok else "Sorry, I couldn't set that alarm."
        # cancel: the alarms at that time (and those days, if she said any); no time = all of them
        alarms = device_alarms(node)
        doomed = [a for a in alarms if not want or ((a.get("h"), a.get("m")) == (want["hour"], want["minute"]) and
                  (not re.search(DAY_RE + r"|week|school|every|daily|tomorrow", text.lower()) or
                   (a.get("d", 0), a.get("o", "")) == (want["days"], want["date"])))]
        if not doomed:
            return "I couldn't find an alarm like that. " + (("Your alarms: " + ", ".join(describe_alarm(a) for a in alarms) + ".") if alarms else "You don't have any alarms.")
        for a in ([{"i": 0}] if len(doomed) == len(alarms) else doomed):
            ha_api(f"/api/services/esphome/{node}_alarm_delete", {"alarm_id": a["i"]})
        left = device_alarms(node)
        return "Okay, no more alarms." if not left else "Okay. Your alarms now: " + ", ".join(describe_alarm(a) for a in left) + "."
    except Exception as e:
        log("alarm failed:", repr(e))
        return "Sorry, I couldn't reach the alarm clock just now."


# ---------- fallback: what the automation's phrases didn't catch ----------
# HA's Pockleberry pipeline runs the automation's sentences first; anything left over comes here as
# a Wyoming "handle" agent. Local qwen reads it (her words stay in the house) and maps it onto a request.

WYOMING_PORT = 10700
INTERPRET_PROMPT = """You are Pockleberry, a bedtime story fairy on a speaker in a 10-year-old girl's bedroom.
Speech-to-text heard the sentence below (it can mishear words) and none of the usual phrases matched.
Work out what she wants. Reply with JSON only: {"kind": "...", "topic": "...", "query": "..."}
- "story": a story, not saying new or old ("tell us a story", "story time please"). topic: what it's about, or "".
- "new": a brand new or made-up story. topic as above.
- "old": one she already has, a favourite. topic as above.
- "replay": one particular story, by its name or what it was about. query: that name or description.
- "classic": a fairy tale or classic story.
- "fairytales": which fairy tales Pockleberry knows. "list": which of her own stories she has.
- "music": play music or sounds. topic: what to play.
- "joke": a joke. topic: what about, or "".
- "alarm_set": set an alarm or wake-up time. "alarm_cancel": delete alarms so they never ring again. "alarm_list": which alarms are set.
- "stop": stop what's playing, or turn off the alarm that's ringing now.
- "time": what time it is.
- "name": who or what Pockleberry is.
- "none": anything else, or you can't tell. Don't guess; "none" is a fine answer."""
NOT_UNDERSTOOD = "Hmm, I'm not sure what you mean. You can ask me for a story, a joke, or some music."


def interpret(text):
    out = json.loads(post_json(FALLBACK_URL or LLM_URL, {
        "model": FALLBACK_MODEL or LLM_MODEL, "temperature": 0, "max_tokens": 80,
        "response_format": {"type": "json_object"},
        "messages": [{"role": "system", "content": INTERPRET_PROMPT}, {"role": "user", "content": text}]}, 10))
    return json.loads(out["choices"][0]["message"]["content"])


class CatchReply:
    """The live HA connection, except a reply is handed back here instead of fired as an event."""
    def __init__(self, ha):
        self.ha, self.said = ha, asyncio.get_running_loop().create_future()

    def __getattr__(self, name):
        return getattr(self.ha, name)

    async def reply(self, rid, speech):
        if not self.said.done():
            self.said.set_result(speech)


async def fallback(text, context):
    try:
        plan = await asyncio.to_thread(interpret, text)
    except Exception as e:
        log("fallback failed:", repr(e))
        return NOT_UNDERSTOOD
    log(f"fallback: {text!r} -> {plan}")
    kind, sat = plan.get("kind"), context.get("satellite_id") or ""
    # ponytail: Voice PE entity naming; look the player up by device if another kind of satellite joins
    player = sat.replace("assist_satellite.", "media_player.").replace("_assist_satellite", "_media_player")
    if kind == "time":
        n = datetime.datetime.now()
        return f"It's {spoken_time(n.hour, n.minute)}."
    if kind == "name":
        return "I'm Pockleberry, your story fairy. Ask me to tell you a story, about anything you like."
    if kind in ("alarm_set", "alarm_cancel", "alarm_list"):
        return await voiced(SVC.ha, sat, "alarms", await asyncio.to_thread(alarm_command, kind, text, sat))
    if kind not in ("story", "new", "old", "replay", "classic", "fairytales", "list", "music", "joke", "stop"):
        return NOT_UNDERSTOOD
    if not SVC.ha:
        return "My story book is asleep right now. Please try again in a minute."
    d = {"kind": kind, "topic": plan.get("topic") or "", "query": plan.get("query") or plan.get("topic") or "",
         "request_id": f"fallback-{time.time()}", "player": player, "satellite": sat}
    if kind == "stop":
        await SVC.handle(SVC.ha, d)
        if player:
            await SVC.ha.call("media_player", "media_stop", None, {"entity_id": player})
        try:  # a ringing or snoozed alarm too
            await asyncio.to_thread(ha_api, f"/api/services/esphome/{alarm_device(sat)}_alarm_stop", {})
        except Exception as e:
            log("alarm stop failed:", repr(e))
        return "Good morning!" if 4 <= datetime.datetime.now().hour < 11 else "Okay. Sweet dreams."
    catch = CatchReply(SVC.ha)
    asyncio.create_task(SVC.handle(catch, d))
    try:
        return await asyncio.wait_for(asyncio.shield(catch.said), 10)
    except TimeoutError:
        return "My story book is asleep right now. Please try again in a minute."


def wy_send(writer, type_, data):
    b = json.dumps(data).encode()
    writer.write(json.dumps({"type": type_, "version": "1.12.0", "data_length": len(b)}).encode() + b"\n" + b)


WY_INFO = {"handle": [{"name": "pockleberry", "attribution": {"name": "storybot", "url": ""}, "installed": True,
           "description": "Pockleberry: local qwen reads what the phrases missed", "version": "1",
           "models": [{"name": "qwen", "attribution": {"name": "storybot", "url": ""}, "installed": True,
                       "description": "local qwen", "version": "1", "languages": ["en"]}]}]}


async def wyoming_client(reader, writer):
    """Minimal Wyoming server: describe -> info, transcript -> handled."""
    try:
        while line := await reader.readline():
            ev = json.loads(line)
            data = ev.get("data") or {}
            if ev.get("data_length"):
                data.update(json.loads(await reader.readexactly(ev["data_length"])))
            if ev.get("payload_length"):
                await reader.readexactly(ev["payload_length"])
            if ev.get("type") == "describe":
                wy_send(writer, "info", WY_INFO)
            elif ev.get("type") == "transcript":
                wy_send(writer, "handled", {"text": await fallback(data.get("text") or "", data.get("context") or {})})
            await writer.drain()
    except Exception as e:
        log("wyoming client:", repr(e))
    finally:
        writer.close()


async def ha_loop():
    import websockets
    svc = SVC
    await asyncio.start_server(wyoming_client, "0.0.0.0", WYOMING_PORT)
    while True:
        try:
            async with websockets.connect(HA_WS, max_size=None) as ws:
                await ws.recv()
                await ws.send(json.dumps({"type": "auth", "access_token": os.environ["HA_TOKEN"]}))
                if json.loads(await ws.recv())["type"] != "auth_ok":
                    raise RuntimeError("HA auth failed")
                ha = svc.ha = HA(ws)
                await ha.send({"type": "subscribe_events", "event_type": "storybot_request"})
                log("connected to HA")
                async for raw in ws:
                    m = json.loads(raw)
                    if m.get("type") == "event":
                        d = m["event"]["data"]
                        log("request", json.dumps(d))
                        asyncio.create_task(svc.handle(ha, d))
                    elif m.get("type") == "result" and not m.get("success"):
                        log("HA error", m.get("error"))
        except Exception as e:
            log("HA connection lost:", repr(e))
        await asyncio.sleep(5)


SVC = Service()


class LibraryHandler(http.server.SimpleHTTPRequestHandler):
    def translate_path(self, path):
        if path.startswith("/_first/"):  # first plays come from /tmp
            return str(FIRST / Path(path.split("?")[0]).name)
        return super().translate_path(path)


def serve_library():
    LIBRARY.mkdir(parents=True, exist_ok=True)
    h = functools.partial(LibraryHandler, directory=str(LIBRARY))
    http.server.ThreadingHTTPServer(("0.0.0.0", 8110), h).serve_forever()


if __name__ == "__main__":
    if sys.argv[1:2] == ["generate"]:
        title, text, t, model = write_story(" ".join(sys.argv[2:]))
        print(json.dumps({"model": model, "seconds": round(t, 1), "words": len(text.split()), "title": title}))
        print(text)
    elif sys.argv[1:2] == ["brief"]:
        print(make_brief(" ".join(sys.argv[2:])))
    elif sys.argv[1:2] == ["classic"]:
        for slug in sys.argv[2:]:
            print(import_classic(slug))
    elif sys.argv[1:2] == ["improve"]:  # nightly with no names: every story not yet improved
        if ACT_URL and not wait_for_actor():
            sys.exit("chatterbox never came up; nothing improved")
        for dirname in sys.argv[2:] or sorted(p.parent.name for p in LIBRARY.glob("*/meta.json")
                                              if not json.loads(p.read_text()).get("improved")):
            try:
                print(dirname, *improve(dirname), flush=True)
            except Exception as e:
                print(dirname, "FAILED", e, flush=True)
    elif sys.argv[1:2] == ["publish"]:
        for slug in sys.argv[2:]:
            (PENDING / f"classic-{slug}").rename(LIBRARY / f"classic-{slug}")
            print("shelved", slug)
    elif sys.argv[1:2] == ["match"]:
        print(match(" ".join(sys.argv[2:])))
    else:
        threading.Thread(target=serve_library, daemon=True).start()
        asyncio.run(ha_loop())
