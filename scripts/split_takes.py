"""Cut one long phone recording of "Pockleberry ... Pockleberry ..." into one WAV per take,
ready for the trainer's Samples → Personal upload.

    python3 scripts/split_takes.py her-round1.m4a ~/.cache/storybot-wake/her
    python3 scripts/split_takes.py dad.m4a ~/.cache/storybot-wake/dad

Takes are the sounds between gaps of >= 0.6 s of quiet; each keeps 0.25 s of padding.
Anything shorter than 0.4 s (a cough, a click) or longer than 2.5 s (talking) is skipped.
Listen to a few before uploading; the trainer's sample manager can also trim and delete.
"""
import re, subprocess, sys
from pathlib import Path

GAP, NOISE, PAD, SHORTEST, LONGEST = 0.6, "-35dB", 0.25, 0.4, 2.5  # calibration knobs


def takes(silences, duration):
    """Turn ffmpeg's [(silence_start, silence_end)] into [(take_start, take_end)]."""
    edges, last = [], 0.0
    for start, end in silences:
        if start > last:
            edges.append((last, start))
        last = end
    if duration > last:
        edges.append((last, duration))
    return [(max(0, a - PAD), min(duration, b + PAD)) for a, b in edges if SHORTEST <= b - a <= LONGEST]


def main(src, out):
    log = subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-i", src, "-af", f"silencedetect=n={NOISE}:d={GAP}",
                          "-f", "null", "-"], capture_output=True, text=True).stderr
    duration = sum(float(x) * 60 ** i for i, x in enumerate(reversed(
        re.search(r"Duration: (\d+):(\d+):([\d.]+)", log).groups())))
    silences = list(zip(map(float, re.findall(r"silence_start: ([\d.]+)", log)),
                        map(float, re.findall(r"silence_end: ([\d.]+)", log))))
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    stem = Path(src).stem
    found = takes(silences, duration)
    for n, (a, b) in enumerate(found, 1):
        subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-i", src, "-ss", f"{a:.2f}",
                        "-to", f"{b:.2f}", "-ac", "1", "-ar", "16000", "-sample_fmt", "s16",
                        str(out / f"{stem}-{n:03d}.wav")], check=True)
    print(f"{len(found)} takes → {out}")


if __name__ == "__main__":
    if sys.argv[1:2] == ["--test"]:
        # quiet 0-1, word 1-1.7, quiet 1.7-3, cough 3-3.2, quiet 3.2-4, talking 4-7, quiet 7-8, word 8-8.8
        t = takes([(0, 1), (1.7, 3), (3.2, 4), (7, 8)], 8.8)
        assert t == [(0.75, 1.95), (7.75, 8.8)], t
        print("ok")
    else:
        main(*sys.argv[1:3])
