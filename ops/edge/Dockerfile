# Edge service of Claire: the reverse proxy rules of docs/implementation/FEDERATION.md Section 10 in one image.
# nginx 1.30.7 is the stable release on 2026-11-22 (nginx.org). License: BSD 2-clause (https://nginx.org/LICENSE).
FROM nginx:1.30.7-alpine

COPY nginx.conf /etc/nginx/nginx.conf
COPY claire/ /etc/nginx/claire/
COPY templates/ /etc/nginx/templates/
# The daily file of the error log (/logs/error.log.<YYYY-MM-DD>): nginx does not rotate it. The entrypoint of the base image runs each executable *.sh file of /docker-entrypoint.d/ before nginx starts.
COPY --chmod=0755 40-claire-edge-log-day.sh /docker-entrypoint.d/40-claire-edge-log-day.sh

# The entrypoint of the base image writes /tmp/edge.conf from the template (NGINX_ENVSUBST_OUTPUT_DIR). Limit envsubst to CLAIRE_EDGE_* variables so Nginx $variables are never touched. Compose gives the user of the Claire services, so that the process can connect to the socket of Claire.
ENV NGINX_ENVSUBST_OUTPUT_DIR=/tmp
ENV NGINX_ENVSUBST_FILTER="^CLAIRE_EDGE_"
EXPOSE 8080
