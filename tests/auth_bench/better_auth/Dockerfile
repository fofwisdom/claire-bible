# Better Auth benchmark sidecar image matching sidecar/fedify/Dockerfile (Deno 2.9.8 + node:sqlite).
# Build context: tests/auth_bench/better_auth/
FROM denoland/deno:2.9.8

WORKDIR /app
COPY deno.json deno.lock THIRD_PARTY_LICENSES.md ./
COPY src ./src

# Freeze dependencies and collect npm license files while keeping /app and DENO_DIR readable by the compose runtime UID/GID.
RUN deno cache --frozen src/main.ts \
    && mkdir -p /app/licenses \
    && cd "$DENO_DIR/npm/registry.npmjs.org" \
    && find . -mindepth 3 -maxdepth 4 -type f \( -iname 'licen[sc]e*' -o -iname 'notice*' -o -iname 'copying*' \) -exec cp --parents {} /app/licenses/ \; \
    && chmod -R a+rX "$DENO_DIR" /app

USER deno
EXPOSE 8787
CMD ["run", "--frozen", "--cached-only", "--allow-net", "--allow-read=/data,/app", "--allow-write=/data", "--allow-env", "src/main.ts"]
