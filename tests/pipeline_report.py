"""What the Voice PE heard and how fast it answered, from HA's own pipeline debug records.

HA keeps the last runs of each pipeline. After a test session, run:
   set -a; source .env; set +a; python3 tests/pipeline_report.py [how_many]

Columns (seconds from the device's run start, i.e. just after the wake word):
  speech_end  STT saw her stop talking      stt   transcript ready
  reply       spoken reply audio ready (the acknowledgement); the device starts playing ~0.3 s later
"""
import asyncio, datetime, json, os, sys
import websockets

PIPELINE = "01m9q2zmj6vw81hc918gx4yt79"  # Pockleberry


async def main(n):
    async with websockets.connect(f"ws://{os.environ['STORYBOT_HA_HOST']}:8123/api/websocket", max_size=None) as ws:
        await ws.recv()
        await ws.send(json.dumps({"type": "auth", "access_token": os.environ["HA_TOKEN"]}))
        await ws.recv()
        i = 0

        async def cmd(**m):
            nonlocal i
            i += 1
            await ws.send(json.dumps({"id": i, **m}))
            while True:
                r = json.loads(await ws.recv())
                if r.get("id") == i:
                    return r["result"]

        runs = (await cmd(type="assist_pipeline/pipeline_debug/list", pipeline_id=PIPELINE))["pipeline_runs"][-n:]
        print(f"{'started':8} {'speech_end':>10} {'stt':>5} {'reply':>6}  heard -> said")
        acks = []
        for run in runs:
            ev = (await cmd(type="assist_pipeline/pipeline_debug/get", pipeline_id=PIPELINE,
                            pipeline_run_id=run["pipeline_run_id"]))["events"]
            t0 = datetime.datetime.fromisoformat(ev[0]["timestamp"])
            at = {e["type"]: (datetime.datetime.fromisoformat(e["timestamp"]) - t0).total_seconds() for e in ev}
            data = {e["type"]: e.get("data") or {} for e in ev}
            heard = ((data.get("stt-end") or {}).get("stt_output") or {}).get("text", "")
            said = (((data.get("intent-end") or {}).get("intent_output") or {}).get("response") or {}) \
                .get("speech", {}).get("plain", {}).get("speech", "")
            err = (data.get("error") or {}).get("message", "")
            f = lambda k: f"{at[k]:.2f}" if k in at else "-"
            if "stt-vad-end" in at and "tts-end" in at:
                acks.append(at["tts-end"] - at["stt-vad-end"])
            print(f"{t0.astimezone():%H:%M:%S} {f('stt-vad-end'):>10} {f('stt-end'):>5} {f('tts-end'):>6}  "
                  f"{heard!r} -> {said!r} {err}")
        if acks:
            acks.sort()
            print(f"\nend of speech -> reply ready: median {acks[len(acks) // 2]:.2f}s, worst {acks[-1]:.2f}s "
                  f"over {len(acks)} runs")


asyncio.run(main(int(sys.argv[1]) if len(sys.argv) > 1 else 20))
