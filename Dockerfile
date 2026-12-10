FROM python:3.12-slim

RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg curl unzip ca-certificates \
 && curl -fsSL https://deno.land/install.sh | DENO_INSTALL=/usr/local sh -s -- -y \
 && rm -rf /var/lib/apt/lists/*

RUN useradd -m -u 1000 user
WORKDIR /home/user/app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY --chown=user . .
RUN chmod +x start.sh
USER user
ENV HOME=/home/user PATH=/home/user/.local/bin:/usr/local/bin:$PATH \
    PYTHONUNBUFFERED=1 STEAL_FAST_CLIPS=1 STEAL_MAX_PARALLEL=1 \
    MALLOC_ARENA_MAX=2 DENO_V8_FLAGS=--max-old-space-size=160
EXPOSE 10000
CMD ["./start.sh"]
