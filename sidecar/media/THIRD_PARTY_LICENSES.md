# Third-Party Licenses of the Media Daemon

This image processes video and audio files in an isolated container without GPL or non-free FFmpeg codecs.
The daemon uses only the Python standard library (`0` third-party PyPI runtime dependencies).

## License Policy

- **No GPL components**: `sidecar/media/Dockerfile` builds FFmpeg with its LGPL-2.1+ default (`--disable-gpl --disable-nonfree --disable-version3 --disable-autodetect`) and uses `libopenh264` instead of `libx264`.
- **No network protocols in FFmpeg**: FFmpeg is compiled with `--disable-network` so media files cannot open network connections.
- **License files in the image**: The image copies the upstream license files to `/app/licenses/` alongside this file at `/app/THIRD_PARTY_LICENSES.md`.

## Runtime Components

| Component | Version | License | Source / Notes |
| :--- | :--- | :--- | :--- |
| `FFmpeg` | 7.1.1 | LGPL-2.1-or-later | Built from source with LGPL-2.1+ default (`--disable-gpl --disable-nonfree --disable-version3 --disable-network --disable-autodetect --enable-libopenh264 --enable-zlib`) (`/app/licenses/ffmpeg/`). |
| `OpenH264` | 2.6.0 | BSD-2-Clause | Built from source for H.264 video encoding (`/app/licenses/openh264/LICENSE`). |
| `zlib` | Debian runtime (`zlib1g`) | Zlib | Runtime compression library used by FFmpeg MP4/MOV/PNG containers. |
| `Python` | 3.15.2 | PSF-2.0 | Standard library only (`http.server`, `subprocess`, `hmac`, `hashlib`, `resource`, `json`, `logging`). |
