FROM python:3.13-slim

WORKDIR /app
COPY pyproject.toml uv.lock ./
COPY alembic.ini ./
COPY backend ./backend
RUN pip install --no-cache-dir uv && uv sync --no-dev

ENV PYTHONUNBUFFERED=1
EXPOSE 8000 8001
