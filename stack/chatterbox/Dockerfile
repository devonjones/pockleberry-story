# Chatterbox (MIT, Resemble AI) for the overnight pass. Versions match the venv it was tuned on.
FROM python:3.14-slim
RUN pip install --no-cache-dir torch==2.15.0 torchaudio==2.11.1 chatterbox-tts==0.1.7 "setuptools<81" soundfile==0.14.0
COPY server.py /app/server.py
ENV HF_HUB_OFFLINE=1 HF_HUB_DISABLE_TELEMETRY=1 PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True
CMD ["python", "-u", "/app/server.py", "/model"]
