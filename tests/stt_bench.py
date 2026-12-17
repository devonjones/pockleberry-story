"""STT accuracy/latency through HA's real STT path (HA -> Wyoming faster-whisper on the server).

Synthesises each phrase with Kokoro (several voices), optionally pitch-shifts it up to
approximate a child's voice, posts it to HA /api/stt/<engine>, and times the round trip.
Silent: nothing plays on any speaker.

  set -a; source .env; set +a; python3 tests/stt_bench.py
"""
import json, os, re, subprocess, tempfile, time, urllib.request

HA = f"http://{os.environ['STORYBOT_HA_HOST']}:8123"
TTS = f"http://{os.environ['STORYBOT_HOST']}:4001/v1/audio/speech"
ENGINE = os.environ.get("STT_ENGINE", "stt.faster_whisper")
PHRASES = [
    "tell me a story",
    "tell me a story about a dragon who is afraid of the dark",
    "tell me a story about my cat Biscuit and a flying bicycle",
    "tell me the moonbeam hedgehog story again",
    "what stories do I have",
    "stop",
    "what's your name",
]
VOICES = ["af_heart", "af_sky", "bf_emma", "am_michael"]
SHIFTS = [0, 4]  # semitones up; +4 is a rough stand-in for a 10-year-old's pitch


def post(url, data, headers):
    req = urllib.request.Request(url, data=data, headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=60) as r:
        return r.read()


def tts_wav(text, voice, semis, path):
    mp3 = post(TTS, json.dumps({"model": "kokoro", "voice": voice, "input": text, "response_format": "mp3"}).encode(),
               {"Authorization": f"Bearer {os.environ['STORYBOT_TTS_KEY']}", "Content-Type": "application/json"})
    f = 2 ** (semis / 12)
    af = f"asetrate=24000*{f},aresample=24000,atempo={1/f}," if semis else ""
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", "-", "-af", af + "aresample=16000", "-ac", "1",
                    "-c:a", "pcm_s16le", path], input=mp3, check=True)


def norm(s):
    return re.sub(r"[^a-z0-9 ]", "", s.lower().replace("what's", "what is")).split()


def main():
    hdr = {"Authorization": f"Bearer {os.environ['HA_TOKEN']}",
           "X-Speech-Content": "format=wav; codec=pcm; sample_rate=16000; bit_rate=16; channel=1; language=en"}
    ok = n = 0
    times = []
    with tempfile.TemporaryDirectory() as d:
        for p in PHRASES:
            for v in VOICES:
                for s in SHIFTS:
                    w = f"{d}/x.wav"
                    tts_wav(p, v, s, w)
                    t = time.monotonic()
                    r = json.loads(post(f"{HA}/api/stt/{ENGINE}", open(w, "rb").read(), hdr))
                    dt = time.monotonic() - t
                    times.append(dt)
                    good = norm(r.get("text") or "") == norm(p)
                    ok += good; n += 1
                    print(f"{'OK ' if good else 'BAD'} {dt:4.2f}s {v:10} +{s}st  {r.get('text')!r}" + ("" if good else f"  (want {p!r})"))
    times.sort()
    print(f"\n{ok}/{n} exact; latency median {times[len(times)//2]:.2f}s, max {times[-1]:.2f}s")


if __name__ == "__main__":
    main()
