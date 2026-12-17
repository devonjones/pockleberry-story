"""Chatterbox over HTTP for the storyteller's overnight pass: lines with feeling (Kokoro reads flat).
POST / {"text", "ref": base64 WAV, "exaggeration"?} -> 16-bit 24 kHz mono PCM. "ref" is a short clip of
that character's Kokoro voice, so he sounds like himself, only louder. Runs on the server (README "Overnight pass")."""
import base64, http.server, json, sys, tempfile, threading
import torch
from chatterbox.tts import ChatterboxTTS

model = ChatterboxTTS.from_local(sys.argv[1], "cuda")  # the model folder; it never downloads
model.t3.half()  # fp16: 2.5 GB peak instead of 3.9, so it fits on the 2060 beside qwen, kokoro and whisper
lock = threading.Lock()  # one GPU, one line at a time


class Handler(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        r = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        with tempfile.NamedTemporaryFile(suffix=".wav") as ref, lock, torch.autocast("cuda", dtype=torch.float16):
            ref.write(base64.b64decode(r["ref"])); ref.flush()
            wav = model.generate(r["text"], audio_prompt_path=ref.name,
                                 exaggeration=float(r.get("exaggeration", 1.2)), cfg_weight=0.3)
        pcm = (wav.squeeze(0).float().clamp(-1, 1) * 32767).short().cpu().numpy().tobytes()
        torch.cuda.empty_cache()  # hand the 2060 back: whisper checks each line right after, beside qwen
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(len(pcm)))
        self.end_headers()
        self.wfile.write(pcm)


http.server.ThreadingHTTPServer(("", 8890), Handler).serve_forever()
