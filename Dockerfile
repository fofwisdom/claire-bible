FROM python:3.15.3-slim

WORKDIR /app

# stdout/stderr 라인 버퍼링 해제 → print 로그가 docker logs 로 즉시 흘러나오게.
ENV PYTHONUNBUFFERED=1

RUN pip install --no-cache-dir uv

# System Chromium for patchright JS SPA rendering, ffmpeg for audio extraction, gosu for privilege drop, and ruby for presentation compilation.
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates chromium ffmpeg gosu tzdata ruby \
    && gem install --no-document 'asciidoctor:~> 2.0.26' 'asciidoctor-revealjs:~> 5.2.0' \
    && rm -rf /var/lib/apt/lists/* /root/.gem /var/lib/gems/*/cache/*

COPY pyproject.toml uv.lock README.md LICENSE.md ./
# stealth extra = curl-cffi + patchright, audio extra = yt-dlp[curl-cffi], ko extra = kiwipiepy
# All Python dependencies (including yt-dlp[curl-cffi]) are pinned and hash-verified via uv.lock.
RUN uv sync --locked --no-dev --no-install-project --extra stealth --extra audio --extra ko \
    && uv cache clean && rm -rf /root/.cache

# 애플리케이션 소스 변경은 위의 대형 의존성 레이어를 무효화하지 않는다.
# /app (src, .venv, plugins) belongs to root; the process user can write only /app/data and /app/vault (docs/implementation/INGESTION.md §2.2). The entrypoint gives those two to CB_UID.
COPY src/ ./src/
# Project plugins (docs/implementation/INGESTION.md §2.2). The plugin folder of the server administrator is a read-only mount at /app/var/plugins.
COPY plugins/ ./plugins/
RUN uv pip install --no-cache --no-deps . \
    && uv cache clean && rm -rf /root/.cache \
    && groupadd -g 1000 claire 2>/dev/null || true \
    && useradd -u 1000 -g 1000 -m -s /bin/bash -d /home/claire claire 2>/dev/null || true \
    && mkdir -p /app/data /app/vault \
    && chown -R 1000:1000 /app/data /app/vault /home/claire

# 빌드마다 바뀌는 식별값은 모든 대형 설치가 끝난 뒤에만 이미지 메타데이터로 주입한다.
ARG CLAIRE_BUILD_COMMIT="unknown"
ARG CLAIRE_IMAGE_TAG="local"
LABEL org.opencontainers.image.revision="$CLAIRE_BUILD_COMMIT" \
      org.opencontainers.image.licenses="MIT"
ENV CLAIRE_BUILD_COMMIT="$CLAIRE_BUILD_COMMIT" \
    CLAIRE_IMAGE_TAG="$CLAIRE_IMAGE_TAG"
RUN if [ "$CLAIRE_BUILD_COMMIT" != "unknown" ] && [ -n "$CLAIRE_BUILD_COMMIT" ]; then \
        echo "$CLAIRE_BUILD_COMMIT" > /app/src/claire/BUILD_COMMIT; \
    fi

# Runtime processes use the environment built above directly. uv remains a
# build/development tool rather than an extra process wrapper for every service.
# /host-bin gives optional host tools (for example ffmpeg) to the container, read-only.
ENV CLAIRE_APP_ROOT=/app \
    HOME=/home/claire \
    PATH="/app/.venv/bin:$PATH:/host-bin" \
    SSL_CERT_FILE=/etc/ssl/certs/ca-certificates.crt \
    SSL_CERT_DIR=/etc/ssl/certs \
    REQUESTS_CA_BUNDLE=/etc/ssl/certs/ca-certificates.crt \
    CURL_CA_BUNDLE=/etc/ssl/certs/ca-certificates.crt

COPY scripts/docker-entrypoint.sh /usr/local/bin/docker-entrypoint.sh
RUN chmod +x /usr/local/bin/docker-entrypoint.sh

# 데이터/볼트는 볼륨 마운트(이미지 미포함). 기본 명령은 compose 에서 override.
ENTRYPOINT ["docker-entrypoint.sh"]
CMD ["claire", "bot"]
