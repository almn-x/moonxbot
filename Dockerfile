FROM docker.io/brainicism/bgutil-ytdlp-pot-provider:2.0.2-deno AS bgutil-provider

FROM docker.io/library/python:3.11-slim
WORKDIR /app
COPY . /app

# ─── FIX 1: HTTPS mirror (apt-get timeout সমাধান) ───
RUN sed -i 's|http://archive.ubuntu.com|https://archive.ubuntu.com|g' /etc/apt/sources.list.d/debian.sources 2>/dev/null || true \
 && sed -i 's|http://deb.debian.org|https://deb.debian.org|g' /etc/apt/sources.list.d/debian.sources 2>/dev/null || true \
 && sed -i 's|http://security.debian.org|https://security.debian.org|g' /etc/apt/sources.list.d/debian.sources 2>/dev/null || true

# ─── FIX 2: BuildKit cache mounts (বিল্ড টাইমআউট সমাধান) ───
RUN --mount=type=cache,target=/var/cache/apt \
    --mount=type=cache,target=/var/lib/apt \
    apt-get -qq update && apt-get -qq install -y \
    git wget ffmpeg mediainfo build-essential \
 && apt-get clean \
 && rm -rf /var/lib/apt/lists/*

RUN python -m venv --copies /opt/venv
ENV PATH="/opt/venv/bin:$PATH"

# ─── FIX 3: pip cache (বিল্ড দ্রুত) ───
RUN --mount=type=cache,target=/root/.cache/pip \
    pip install --no-cache-dir -r requirements.txt "yt-dlp[default]" "bgutil-ytdlp-pot-provider"

ARG DENO_VERSION=2.9.9
ARG TARGETARCH
RUN set -eux; \
    case "${TARGETARCH}" in \
        arm64) DENO_ARCH="aarch64-unknown-linux-gnu" ;; \
        amd64) DENO_ARCH="x86_64-unknown-linux-gnu" ;; \
        *) echo "Unsupported architecture: ${TARGETARCH}"; exit 1 ;; \
    esac; \
    wget --timeout=30 --tries=5 \
        "https://github.com/denoland/deno/releases/download/v${DENO_VERSION}/deno-${DENO_ARCH}.zip" \
        -O /tmp/deno.zip; \
    python -c "import zipfile; zipfile.ZipFile('/tmp/deno.zip').extract('deno', '/usr/local/bin')"; \
    chmod +x /usr/local/bin/deno; \
    rm /tmp/deno.zip

COPY --from=bgutil-provider /app /opt/bgutil
ENV DENO_DIR=/opt/bgutil/.cache/deno
RUN chmod +x /app/docker-entrypoint.sh
ENTRYPOINT ["/app/docker-entrypoint.sh"]
CMD ["python", "main.py"]
