FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /bin/

ENV PYTHONUNBUFFERED=1
ENV DATABASE_PATH=/app/data/seen_ads.db
ENV PORT=8080

WORKDIR /app

COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev

COPY *.py config.yaml ./
COPY webapp ./webapp
RUN mkdir -p /app/data

EXPOSE 8080

CMD ["uv", "run", "--no-sync", "python", "main.py"]
