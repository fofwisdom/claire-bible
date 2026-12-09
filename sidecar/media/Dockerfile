# Standalone media processing daemon image.
# Build context: sidecar/media/
#
# License policy: build OpenH264 (BSD-2-Clause) and FFmpeg (LGPL-2.1-or-later) from pinned source archives.
# Do NOT pass --enable-gpl, --enable-nonfree, or install GPL codecs (such as libx264).

FROM python:3.15.2-slim AS builder

ARG OPENH264_VERSION=2.6.0
ARG OPENH264_SHA256=558544ad358283a7ab2930d69a9ceddf913f4a51ee9bf1bfb9e377322af81a69
ARG FFMPEG_VERSION=7.1.1
ARG FFMPEG_SHA256=733984395e0dbbe5c046abda2dc49a5544e7e0e1e2366bba849222ae9e3a03b1

RUN apt-get update && apt-get install -y --no-install-recommends build-essential ca-certificates curl nasm pkg-config xz-utils zlib1g-dev \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /build

RUN curl -fsSL "https://github.com/cisco/openh264/archive/refs/tags/v${OPENH264_VERSION}.tar.gz" -o openh264.tar.gz \
    && echo "${OPENH264_SHA256}  openh264.tar.gz" | sha256sum -c - \
    && tar -xzf openh264.tar.gz \
    && cd "openh264-${OPENH264_VERSION}" \
    && make -j"$(nproc)" PREFIX=/opt/openh264 install \
    && mkdir -p /opt/licenses/openh264 \
    && cp LICENSE /opt/licenses/openh264/LICENSE

RUN curl -fsSL "https://ffmpeg.org/releases/ffmpeg-${FFMPEG_VERSION}.tar.xz" -o ffmpeg.tar.xz \
    && echo "${FFMPEG_SHA256}  ffmpeg.tar.xz" | sha256sum -c - \
    && tar -xJf ffmpeg.tar.xz \
    && cd "ffmpeg-${FFMPEG_VERSION}" \
    && PKG_CONFIG_PATH=/opt/openh264/lib/pkgconfig ./configure \
        --prefix=/opt/ffmpeg \
        --disable-version3 \
        --disable-gpl \
        --disable-nonfree \
        --disable-debug \
        --disable-doc \
        --disable-ffplay \
        --disable-network \
        --disable-autodetect \
        --enable-libopenh264 \
        --enable-zlib \
        --enable-pic \
        --enable-shared \
        --disable-static \
        --extra-ldflags="-Wl,-rpath,/opt/ffmpeg/lib:/opt/openh264/lib" \
    && make -j"$(nproc)" \
    && make install \
    && mkdir -p /opt/licenses/ffmpeg \
    && cp COPYING.LGPLv2.1 COPYING.LGPLv3 LICENSE.md /opt/licenses/ffmpeg/


FROM python:3.15.2-slim

ENV PYTHONUNBUFFERED=1 \
    PATH="/opt/ffmpeg/bin:$PATH" \
    LD_LIBRARY_PATH="/opt/ffmpeg/lib:/opt/openh264/lib"

RUN apt-get update && apt-get install -y --no-install-recommends zlib1g \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd -g 1000 claire 2>/dev/null || true \
    && useradd -u 1000 -g 1000 -m -s /bin/sh -d /home/claire claire 2>/dev/null || true

COPY --from=builder /opt/openh264 /opt/openh264
COPY --from=builder /opt/ffmpeg /opt/ffmpeg
COPY --from=builder /opt/licenses /app/licenses

WORKDIR /app
COPY THIRD_PARTY_LICENSES.md README.md auth.py log_setup.py transcode.py server.py ./

RUN chmod -R a+rX /opt/openh264 /opt/ffmpeg /app && /opt/ffmpeg/bin/ffmpeg -version >/dev/null && /opt/ffmpeg/bin/ffprobe -version >/dev/null

USER claire
EXPOSE 8792

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 CMD ["python3", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8792/healthz', timeout=3).read()"]

CMD ["python3", "server.py"]
