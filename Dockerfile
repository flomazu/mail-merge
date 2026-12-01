# Optional container wrapper around the same commands as a local pip install.
# Two targets from one Dockerfile:
#   docker build -t mail-merge .                    CLI (default, last stage)
#   docker build --target web -t mail-merge-web .   web form
# Config, lists, templates and output are mounted at runtime; nothing
# customer-specific and no secrets are baked into the images.

# Shared base: small official Python image (Debian without extras) and the sources.
FROM python:3.14-slim AS base

# No .pyc files in the image, log output appears immediately.
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app
COPY pyproject.toml README.md LICENSE ./
COPY src ./src
# Run as a normal user instead of root (user ID 1000).
RUN useradd --create-home --uid 1000 app


# Web form: installed with the "web" extra (Flask), so the CLI image stays small.
FROM base AS web
RUN pip install --no-cache-dir ".[web]"
USER app
EXPOSE 8000
# Inside the container the form must listen on all interfaces; which machines can
# reach it is decided by the published port (see compose.yaml).
ENTRYPOINT ["mail-merge-web", "--host", "0.0.0.0"]
CMD ["--templates", "/templates", "--mailings", "/mailings"]


# CLI: installed exactly like a local `pip install .`.
FROM base AS cli
RUN pip install --no-cache-dir .
USER app

# Mount point for config, recipient list, template and output.
WORKDIR /data

# `docker run mail-merge --config config.yaml` runs `mail-merge --config config.yaml`.
ENTRYPOINT ["mail-merge"]
CMD ["--help"]
