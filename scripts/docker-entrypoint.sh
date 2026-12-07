#!/usr/bin/env bash
set -e

# 1. If extra CA certificates are mounted into /extra-certs, install them into container's trust store (runs as root)
if [ -d "/extra-certs" ]; then
  found_certs=0
  for cert_file in /extra-certs/*.crt /extra-certs/*.pem; do
    if [ -f "$cert_file" ]; then
      cp -f "$cert_file" /usr/local/share/ca-certificates/ 2>/dev/null || true
      found_certs=1
    fi
  done

  if [ "$found_certs" -eq 1 ]; then
    update-ca-certificates > /dev/null 2>&1 || true
  fi
fi

# 2. Privileged drop to target host UID / GID
TARGET_UID="${CB_UID:-1000}"
TARGET_GID="${CB_GID:-1000}"

# If running explicitly as root, bypass privilege drop
if [ "$TARGET_UID" = "0" ] || [ "$TARGET_UID" = "root" ]; then
  exec "$@"
fi

# The image has the user and the group `claire` with the ID 1000. When the host user has a different ID (CB_UID, CB_GID), that user and that group get the ID of the host user: a second account with the name `claire` cannot be made. A command that fails stops the start (set -e) and shows its message.
if ! getent group "$TARGET_GID" >/dev/null 2>&1; then
  if getent group claire >/dev/null 2>&1; then
    groupmod -g "$TARGET_GID" claire
  else
    groupadd -g "$TARGET_GID" claire
  fi
fi

if ! getent passwd "$TARGET_UID" >/dev/null 2>&1; then
  if getent passwd claire >/dev/null 2>&1; then
    usermod -u "$TARGET_UID" -g "$TARGET_GID" claire
  else
    useradd -u "$TARGET_UID" -g "$TARGET_GID" -m -s /bin/bash -d /home/claire claire
  fi
fi

USER_HOME="$(getent passwd "$TARGET_UID" | cut -d: -f6)"
if [ -z "$USER_HOME" ]; then
  echo "docker-entrypoint: the user ID $TARGET_UID (CB_UID) has no home directory in the container" >&2
  exit 1
fi
mkdir -p "$USER_HOME" /app/data /app/vault

# Automatically align ownership of user home and application data/vault
# so existing volumes from previous root deployments are seamlessly migrated without manual host intervention!
chown -R "$TARGET_UID:$TARGET_GID" "$USER_HOME" /app/data /app/vault 2>/dev/null || true

export HOME="$USER_HOME"

# 3. Drop privileges and execute command via gosu
exec gosu "$TARGET_UID:$TARGET_GID" "$@"
