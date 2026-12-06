# syntax=docker/dockerfile:1
#
# Wisecow runtime image.
#
# The upstream application is a single bash script that pipes `fortune` through
# `cowsay` and serves the result over a raw netcat listener on port 4499. There is
# nothing to compile, so this image contains only the interpreter, the two CLI
# tools the script shells out to, and the script itself.
#
# Base is pinned by digest so rebuilds are reproducible.
FROM debian:bookworm-slim@sha256:e67eeead736ff7bbe258ef088bff683635c561b1fcfefad0806c1df4ab49ce0e

SHELL ["/bin/bash", "-o", "pipefail", "-c"]

ARG DEBIAN_FRONTEND=noninteractive

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        ca-certificates \
        cowsay \
        curl \
        fortune-mod \
        fortunes-min \
        netcat-openbsd \
        passwd \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --gid 10001 wisecow \
    && useradd --uid 10001 --gid 10001 --home-dir /app --shell /usr/sbin/nologin wisecow \
    && mkdir -p /app \
    && chown 10001:10001 /app

# Debian ships cowsay and fortune under /usr/games, which is not on the default
# PATH of a non-login shell. Without this the script's dependency check fails.
ENV PATH="/usr/games:${PATH}"

# Build-time guard: fortune-mod only recommends the cookie database, so a
# --no-install-recommends install leaves `fortune` with no data. It then prints
# "No fortunes found" to stderr and nothing to stdout, `cowsay $mod` degrades to
# bare `cowsay`, and bare cowsay reads a message body from stdin, which never
# arrives. The app listened on 4499 but never answered a request.
RUN quote="$(/usr/games/fortune)" \
    && test -n "${quote}" \
    && printf '%s\n' "${quote}" | /usr/games/cowsay >/dev/null \
    && echo "fortune data and cowsay verified at build time"

COPY wisecow.sh /usr/local/bin/wisecow.sh
RUN chmod 0755 /usr/local/bin/wisecow.sh

# The script creates a fifo named `response` in its working directory, so /app
# must be writable at runtime (mounted as an emptyDir in Kubernetes).
WORKDIR /app

USER 10001:10001

EXPOSE 4499

HEALTHCHECK --interval=30s --timeout=5s --start-period=5s --retries=3 \
    CMD curl -fsS --max-time 4 http://127.0.0.1:4499/ >/dev/null || exit 1

ENTRYPOINT ["/usr/local/bin/wisecow.sh"]

LABEL org.opencontainers.image.title="wisecow" \
      org.opencontainers.image.description="Wisecow: cowsay wisdom served over HTTP on port 4499" \
      org.opencontainers.image.source="https://github.com/nyrahul/wisecow" \
      org.opencontainers.image.licenses="Apache-2.0"
