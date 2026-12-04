FROM python:3.13-slim

ARG UID=1000
ARG GID=1000

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_CACHE_DIR=/tmp/uv-cache \
    UV_LINK_MODE=copy

# git + ripgrep let Coder's list_files/grep use their fast paths in the sandbox.
RUN apt-get update \
 && apt-get install -y --no-install-recommends git ripgrep \
 && rm -rf /var/lib/apt/lists/*

COPY requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir uv \
 && pip install --no-cache-dir -r /tmp/requirements.txt

# Match the host user so agent-created files in ./sandbox are owned by you.
RUN groupadd -g "${GID}" app 2>/dev/null || true \
 && useradd -u "${UID}" -g "${GID}" -m app 2>/dev/null || true \
 && mkdir -p /workspace \
 && chown "${UID}:${GID}" /workspace

USER app
WORKDIR /workspace
