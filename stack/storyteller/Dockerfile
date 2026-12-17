FROM python:3.13-slim
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg && rm -rf /var/lib/apt/lists/*
RUN pip install --no-cache-dir websockets==15.0.1 anthropic==2.20.0
COPY app.py prompt.txt brief.txt classic.txt classics.json waiting.txt fairies.json /app/
CMD ["python", "-u", "/app/app.py"]
