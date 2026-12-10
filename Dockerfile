FROM python:3.12-slim

RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg curl unzip git ca-certificates gnupg \
 && curl -fsSL https://deb.nodesource.com/setup_22.x | bash - \
 && apt-get install -y --no-install-recommends nodejs \
 && curl -fsSL https://deno.land/install.sh | DENO_INSTALL=/usr/local sh -s -- -y \
 && rm -rf /var/lib/apt/lists/*

# PO-token server that helps YouTube work from cloud servers
RUN git clone --depth 1 https://github.com/Brainicism/bgutil-ytdlp-pot-provider /opt/bgutil \
 && cd /opt/bgutil/server && npm ci && npx tsc

RUN useradd -m -u 1000 user
WORKDIR /home/user/app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY --chown=user . .
RUN chmod +x start.sh
USER user
ENV HOME=/home/user PATH=/home/user/.local/bin:/usr/local/bin:$PATH \
    PYTHONUNBUFFERED=1 STEAL_FAST_CLIPS=1 STEAL_MAX_PARALLEL=1
EXPOSE 10000
CMD ["./start.sh"]
