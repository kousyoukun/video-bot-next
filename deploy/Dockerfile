FROM denoland/deno:bin AS deno

FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    VDL_CONFIG=/app/config.toml

COPY --from=deno /deno /usr/local/bin/deno

RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg ca-certificates \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY pyproject.toml ./
COPY src ./src
RUN pip install --upgrade pip && pip install .

RUN mkdir -p /data/downloads /data/sessions
VOLUME ["/data"]

ENTRYPOINT ["python", "-m", "vdl"]
CMD ["--config", "/app/config.toml"]
