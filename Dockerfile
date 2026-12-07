FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /bin/

ENV PYTHONUNBUFFERED=1
ENV DATABASE_PATH=/app/data/seen_ads.db

WORKDIR /app

COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev

COPY *.py config.yaml ./
RUN mkdir -p /app/data

CMD ["uv", "run", "--no-sync", "python", "main.py"]
