FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
# Piper (TTS open source). Model suara dipasang lewat volume /models.
RUN pip install --no-cache-dir piper-tts
COPY livehost ./livehost
COPY tools ./tools
RUN useradd -m app && mkdir -p /app/data && chown -R app /app
USER app
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=5s --start-period=40s --retries=5 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8080/api/me', timeout=4).status == 200 else 1)"
ENTRYPOINT ["python", "-m", "livehost.main"]
