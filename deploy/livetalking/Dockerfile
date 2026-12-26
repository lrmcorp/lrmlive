# LiveTalking (Apache-2.0) + pengatur host lrmlive, untuk mesin dengan GPU NVIDIA.
FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg git g++ make && rm -rf /var/lib/apt/lists/*
WORKDIR /app
RUN git init -q . && git fetch -q --depth 1 https://github.com/lipku/LiveTalking 6bdf4ddb889e2667508541f2515a756537fc901b \
 && git checkout -q FETCH_HEAD && rm -rf .git
RUN pip install --no-cache-dir torch==2.9.1 torchvision==0.24.1 torchaudio==2.9.1
COPY requirements.txt lrm-requirements.txt
RUN pip install --no-cache-dir -r lrm-requirements.txt
COPY rtmp.py streamout/rtmp.py
COPY host_server.py make_host.py download_models.py ./
ENV TORCH_HOME=/app/models/torch PYTHONUNBUFFERED=1
CMD ["python", "host_server.py"]
