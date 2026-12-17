from pathlib import Path
"""Self-check for the parts of the story service that don't need HA, the LLM or the GPU.
   python3 tests/test_storyteller.py"""
import os, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "stack", "storyteller"))
import app

S = [  # newest first, as stories() returns them
    {"title": "Pip and the Moonbeam Jar", "request": "a hedgehog", "dir": "c"},
    {"title": "The Dragon Who Loved Lanterns", "request": "a dragon who is afraid of the dark", "dir": "b"},
    {"title": "Biscuit's Flying Bicycle", "request": "my cat Biscuit and a flying bicycle", "dir": "a"},
]
m = lambda q: (app.match(q, S) or {}).get("dir")
assert m("tell me the moonbeam story again") == "c"
assert m("the dragon one") == "b"
assert m("the one about the hedgehog") == "c"           # request words count
assert m("biscuits bicycle") == "a"                      # fuzzy spelling
assert m("the dragan story") == "b"                      # mis-heard word
assert m("the unicorn story") is None
assert m("the story") is None                            # nothing meaningful asked

t, body = app.parse_story('**Title: "The Sleepy Star."**\n\nOnce upon a time.\nShe yawned.\n\n\nThe end.')
assert t == "The Sleepy Star" and body == "Once upon a time. She yawned.\n\nThe end.", (t, body)
assert app.parse_story("Once upon a time")[0] is None

assert app.spoken_list([]).startswith("You don't have")
assert app.spoken_list(S[:1]) == "You have one story: Pip and the Moonbeam Jar."
assert app.spoken_list(S).endswith("and Biscuit's Flying Bicycle.")
# "a story about X" replays only solid matches; anything looser gets a new story
about = lambda q: [x["dir"] for x in app.matches(q, S, app.ABOUT_THRESHOLD)]
assert about("a dragon") == ["b"] and about("a hedgehog") == ["c"]
assert about("a dragan") == []                           # fuzzy is fine for replay, not here
assert about("a dragon and a unicorn") == []             # half a match: write a new one
assert about("") == []

# brief check: names pass through; numbers and runaway text mean write locally
assert app.check_brief({"idea": "Emma and her dog Biscuit find a door"}) == "Emma and her dog Biscuit find a door"
for idea in ["a door at 12 Elm Street", "", "x" * 201]:
    try:
        app.check_brief({"idea": idea}); raise AssertionError(idea)
    except ValueError:
        pass
# character voices: quotes found in code, the words never change
txt = 'Pip looked up. “Hello,” she said. "Hi!" said the badger, yawning.'
seg = app.segments(txt)
assert [q for q, _ in seg] == [False, True, False, True, False] and "".join(t for _, t in seg) == txt, seg
assert app.segments("No one speaks.") == [(False, "No one speaks.")]
old = "'Now my dears,' said old Mrs. Rabbit, 'don't go into the garden.' Peter didn't listen."
seg = app.segments(old)
assert [t for q, t in seg if q] == ["'Now my dears,'", "'don't go into the garden.'"], seg
# the writer marks speakers inline; the saved text comes out clean
raw = '{Pip}“Hello,” said Pip.\n\n{Old Badger} "Hm," said the badger.\n\nCast: Pip=bf_lily; Old Badger=bm_george'
clean, cast = app.split_script(raw)
assert clean == '“Hello,” said Pip.\n\n"Hm," said the badger.', clean
assert cast == {"characters": {"Pip": "bf_lily", "Old Badger": "bm_george", "Narrator": app.VOICE}, "speakers": ["Pip", "Old Badger"]}, cast
assert app.split_script('{Narrator}“Ow!” they said.\n\nCast: Pip=bf_lily')[1]["speakers"] == ["Narrator"]  # said together
assert app.split_script('{Pip}“Hi,” said Pip, “bye.”\n\nCast: Pip=bf_lily')[1]["speakers"] == ["Pip", "Pip"]  # carries on
assert app.split_script('“Hi.”\n\n{Pip}“Bye.”\n\nCast: Pip=bf_lily')[1] is None    # nobody to carry on from
assert app.split_script('{Pip}“Hi.”\n\nCast: Pip=not_a_voice')[1] is None         # unknown voice
assert app.split_script('No one speaks.') == ("No one speaks.", None)
# a real pause goes in after every "...", longer for slower voices
import base64 as _b64, json as _json
_pcm = bytes(range(200)) * 240                               # 1 s of fake audio
_fake = lambda url, body, *a, **k: _json.dumps({"audio": _b64.b64encode(_pcm).decode(), "timestamps": [
    {"word": "one...", "start_time": 0.1, "end_time": 0.5}, {"word": "come", "start_time": 0.6, "end_time": 1.0}]}).encode()
_orig, app.post_json = app.post_json, _fake
out = app.speak("young one... come", "af_heart")
assert len(out) == len(_pcm) + 2 * int(24000 * app.PAUSE / app.SPEED) and out[:24000] == _pcm[:24000], len(out)
app.MADE["wizard"] = {"base": "x", "speed": 0.7}
assert len(app.speak("x", "wizard")) == len(_pcm) + 2 * int(24000 * app.PAUSE / 0.7)
# bedtime reads all-Kokoro; the overnight pass sends characters' lines to Chatterbox, never narration
import tempfile as _tf
app.ACT_URL, app.REFS, calls = "http://act/", Path(_tf.mkdtemp()) / "refs", []
# alarms: what she says -> what the Voice PE stores (now = Wednesday 2026-12-16, 7:30 PM)
import datetime as _dt
NOW = _dt.datetime(2026, 12, 16, 19, 30)
pa = lambda t: app.parse_alarm(t, NOW)
A = lambda h, m, d=0, date="": {"hour": h, "minute": m, "days": d, "date": date}
assert pa("set an alarm for 7") == A(7, 0, date="2026-12-17")                     # bare hour: morning, next one
assert pa("wake me up at 6:30 a.m.") == A(6, 30, date="2026-12-17")
assert pa("set an alarm for 9 pm") == A(21, 0, date="2026-12-16")                 # still ahead today
assert pa("set an alarm for 7 tomorrow") == A(7, 0, date="2026-12-17")
assert pa("set an alarm for Wednesday at 5") == A(5, 0, date="2026-12-23")        # today's 5 AM is gone
assert pa("set an alarm for weds at 5 pm") == A(17, 0, date="2026-12-23")
assert pa("set an alarm for thursday at 5") == A(5, 0, date="2026-12-17")
assert pa("set an alarm every thursday at 5") == A(5, 0, 16)
assert pa("set an alarm for weds moving forward at 5") == A(5, 0, 8)
assert pa("wake me up on mondays and wednesdays at 6:45") == A(6, 45, 2 | 8)
assert pa("set a school day alarm for 7") == A(7, 0, 62)
assert pa("set a weekend alarm for eight thirty") == A(8, 30, 65)
assert pa("set an alarm for seven every day") == A(7, 0, 127)
assert pa("set an alarm for 12 pm") == A(12, 0, date="2026-12-17")
assert pa("set an alarm for 7 in the evening") == A(19, 0, date="2026-12-17")
assert pa("set an alarm") is None
assert app.describe_alarm(A(5, 0, 16), NOW) == "5 in the morning on Thursdays"
assert app.describe_alarm(A(7, 0, 62), NOW) == "7 in the morning on school days"
assert app.describe_alarm(A(6, 45, 10), NOW) == "6:45 in the morning on Mondays and Wednesdays"
assert app.describe_alarm(A(7, 0, date="2026-12-17"), NOW) == "7 in the morning tomorrow"
assert app.describe_alarm(A(5, 0, date="2026-12-23"), NOW) == "5 in the morning on December 23"  # a week out: the date
assert app.describe_alarm({"h": 17, "m": 0, "d": 0, "o": "2026-12-19"}, NOW) == "5 in the evening on Saturday"
assert app.spoken_time(12, 0) == "noon" and app.spoken_time(21, 15) == "9:15 at night" and app.spoken_time(13, 5) == "1:05 in the afternoon"
assert app.alarm_device("assist_satellite.home_assistant_voice_1a2b3c_assist_satellite") == "home_assistant_voice_1a2b3c"

assert app.fairy("alarms")["name"] == "Dawnwhistle" and app.fairy("stories") is app.FAIRIES[0]
assert app.fairy("anything new") is app.FAIRIES[0]                                  # unowned skills: the host

def _route(url, body, *a, **k):
    calls.append(url)
    if url == app.ACT_URL:
        if body["text"] == "boom goes the dynamite": raise OSError("down")
        assert body["ref"]
        return b"\1\1" * 10
    return _fake(url, body)
app.post_json = _route
app.says = lambda pcm, text: True  # Whisper's check, tested below with close()
cast = {"characters": {"Pip": "am_puck"}, "speakers": ["Pip"]}
app.voice_cast('Pip said, "Stop right there, you!"', cast, "af_heart")
assert app.ACT_URL not in calls, calls
app.voice_cast('Pip said, "Stop right there, you!"', cast, "af_heart", acting=True)
assert calls.count(app.ACT_URL) == 1 and (app.REFS / "am_puck.wav").exists(), calls
app.MADE["shy"] = {"base": "am_puck", "act": False}
app.voice_cast('Pip said, "Stop right there, you!"', {"characters": {"Pip": "shy"}, "speakers": ["Pip"]}, "af_heart", acting=True)
assert calls.count(app.ACT_URL) == 1, calls  # "act": False stays on Kokoro
try:
    app.act("boom goes the dynamite", "am_puck"); raise AssertionError("overnight failures must raise, not fall back")
except OSError:
    pass
# acted lines must say their words (real outputs Chatterbox gave for the camel)
assert app.close("Humph!", "Hmph!") and app.close("with this humph on my back?", "With this hump for my back.")
assert not app.close("Humph!", "Dude, I'm gonna...") and not app.close("How can I,", "Deuce. How could I?")
assert not app.close("Humph!", "Oh") and not app.close("Humph!", "Follow!")
_says, app.says, tries = app.says, None, []
app.says = lambda pcm, text: tries.append(text) or len(tries) == 3   # garbled twice, then right
assert app.act("Hi there, my friend", "am_puck") == b"\1\1" * 10 and len(tries) == 3
tries.clear(); app.says = lambda pcm, text: tries.append(1) and False   # never right: Kokoro reads it
assert app.act("Hi there, my friend", "am_puck") == app.speak("Hi there, my friend", "am_puck") and len(tries) == 3
app.says = _says
# moods: {Pip!} big, {Pip~} quiet; very short lines never go to Chatterbox
sent = []
app.post_json = lambda url, body, *a, **k: sent.append(body.get("exaggeration")) or (b"\1\1" * 10 if url == app.ACT_URL else _fake(url, body))
app.voice_cast('"Stop right there, you thief!" "Oh please do come in." "Humph!"',
               {"characters": {"Pip": "am_puck"}, "speakers": ["Pip!", "Pip~", "Pip"]}, "af_heart", acting=True)
assert [x for x in sent if x] == [1.6, 0.5], sent  # "Humph!" went to Kokoro
sent.clear(); app.act("I'll humph him if you will wait", "am_puck")
assert not [x for x in sent if x], sent  # a word Chatterbox can't say: Kokoro, with its IPA
assert app.split_script('{Pip!}"Stop!"\n\nCast: Pip=am_puck')[1]["speakers"] == ["Pip!"]
app.post_json = _route
# improve: re-reads a saved story from its stored cast, keeps the first read, marks it done
_lib, app.LIBRARY, app.FIRST = app.LIBRARY, Path(_tf.mkdtemp()), Path(_tf.mkdtemp())
d = app.LIBRARY / "s"; d.mkdir()
(d / "story.txt").write_text('Title\n\nPip said, "Stop!" They both said "Ow."')
(d / "story.mp3").write_bytes(b"old")
(d / "meta.json").write_text(_json.dumps({"voice": "af_heart", "cast": {"narrator": "af_heart", "Pip": "am_puck"}, "speakers": ["Pip", "Narrator"]}))
_mp3, app.to_mp3 = app.to_mp3, lambda w, m: m.write_bytes(w.read_bytes())
app.improve("s")
assert (d / "story-plain.mp3").read_bytes() == b"old" and (d / "story.mp3").read_bytes()[:4] == b"RIFF"
assert _json.loads((d / "meta.json").read_text())["improved"] and app.improve("s")[0] == "already improved"
app.to_mp3, app.LIBRARY, app.FIRST, app.ACT_URL = _mp3, _lib, Path("/tmp/storybot-first"), ""
app.post_json = _orig
# first plays are served from /tmp, never from outside it
h = app.LibraryHandler.__new__(app.LibraryHandler); h.directory = str(app.LIBRARY)
assert h.translate_path("/_first/x.wav") == str(app.FIRST / "x.wav")
assert h.translate_path("/_first/../../etc/passwd") == str(app.FIRST / "passwd")
# made voices: Kokoro gets the base voice; the effect runs on the PCM (needs ffmpeg)
assert app.effect(b"\0\1" * 100, "am_puck") == b"\0\1" * 100  # no effect, untouched
# WAV -> MP3 (needs ffmpeg)
import shutil, tempfile, wave as _wave
if shutil.which("ffmpeg"):
    t = Path(tempfile.mkdtemp())
    with _wave.open(str(t / "a.wav"), "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(24000); w.writeframes(b"\0\0" * 24000)
    app.to_mp3(t / "a.wav", t / "a.mp3")
    assert (t / "a.mp3").stat().st_size > 1000 and not (t / "a.part.mp3").exists()
    shutil.rmtree(t)
    assert 48000 <= len(app.effect(b"\1\0" * 24000, "ghost")) < 72000  # echo adds a short tail
print("ok")
