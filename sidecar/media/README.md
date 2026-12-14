# Claire Media Daemon (`sidecar/media`)

Standalone video and audio transcoding daemon for federated ActivityPub attachments (`FNU2c-2`, Contract `1.34`).

## Design Rules

- **Isolated network**: Runs only on an internal Docker network with no external egress and no host ports.
- **Zero `.env` secrets**: Receives only its operational environment variables and a read-only mount of `media_service.key` (the key of the media channel only; it does not open the internal federation API).
- **Hardened container**: Non-root user (`CB_UID:CB_GID`), `read_only: true`, `tmpfs: ["/tmp", "/var/tmp"]`, `cap_drop: [ALL]`, `no-new-privileges:true`, `mem_limit`, `cpus`, `pids_limit`, and `create_host_path: false` bind mounts.
- **Zero PyPI dependencies**: Pure Python standard library (`ThreadingHTTPServer`, `subprocess`, `hmac`, `resource`).
- **License safety**: Uses LGPL-2.1+ FFmpeg (LGPL-2.1+ default with `--disable-gpl --disable-nonfree --disable-version3 --disable-network`) with `libopenh264` (`BSD-2-Clause`) and FFmpeg built-in `aac` (`LGPL-2.1+`). See [`THIRD_PARTY_LICENSES.md`](THIRD_PARTY_LICENSES.md).

## Mastodon 4.3+ Limits and Outputs

- **Video** (`.mp4`, `.webm`, `.mov`, `.m4v`, max `99 MiB`): transcoded to H.264 (`libopenh264`, `yuv420p`, max `1920x1080`) + AAC MP4 with `-movflags +faststart` (`video/mp4`) and a poster JPEG frame (`poster.jpg`).
- **Audio** (`.mp3`, `.ogg`, `.oga`, `.wav`, `.flac`, `.opus`, `.aac`, `.m4a`, `.3gp`, max `40 MiB`): normalized to AAC MP4 with `-movflags +faststart` (`audio/mp4`, `output.m4a`) with video/metadata streams removed.

## HTTP API

Authenticated endpoints verify `x-claire-timestamp` (60s window) and `x-claire-signature` (HMAC-SHA256 over `{METHOD}\n{target}\n{timestamp}\n{sha256(body)}`) with `CLAIRE_MEDIA_KEY_FILE`.

- `GET /healthz`: unauthenticated readiness check returning `200 {"ok": true}`.
- `POST /jobs`: signed JSON `{"job_id": "<safe_id>", "kind": "video"|"audio", "input_name": "<filename>"}` reading `/staging/{job_id}/{input_name}`; returns `202 {"job_id": "...", "status": "queued"}`.
- `GET /jobs/{job_id}`: signed poll endpoint returning `200 {"job_id", "status", "output_name", "poster_name", "media_type", "byte_size", "width", "height", "duration", "error"}`.
- `DELETE /jobs/{job_id}`: signed cleanup endpoint that cancels an active job and deletes its job state (`200 {"deleted": true}`).

## Environment Variables

- `CLAIRE_MEDIA_HOST`: listen address (default `0.0.0.0`).
- `CLAIRE_MEDIA_PORT`: listen port (default `8792`).
- `CLAIRE_MEDIA_STAGING_DIR`: shared staging directory (default `/staging`).
- `CLAIRE_MEDIA_KEY_FILE`: 32-byte HMAC key path (default `/data/auth/media_service.key`). Each request carries `x-claire-timestamp`, `x-claire-nonce`, and `x-claire-signature`; the signature input starts with the audience `claire-media-daemon`, and the daemon refuses a nonce that it accepted before.
- `CLAIRE_MEDIA_LOG_FILE`: UTC daily rotating log path (Compose sets `/logs/media.log`).
- `CLAIRE_MEDIA_WORKERS`: concurrent transcode workers (`1`–`4`, default `2`).
- `CLAIRE_MEDIA_FFMPEG_TIMEOUT`: transcode timeout in seconds (default `120`).
- `CLAIRE_MEDIA_FFPROBE_TIMEOUT`: probe/poster timeout in seconds (default `15`).
- `CLAIRE_MEDIA_SUBPROCESS_AS_BYTES`: `RLIMIT_AS` virtual memory limit per child process in bytes (default `1610612736`).
