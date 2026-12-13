FROM python:3.12-slim
COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv
WORKDIR /app
COPY pyproject.toml uv.lock* ./
RUN uv sync --no-dev
COPY server.py .
ENV PORT=8000
EXPOSE 8000
CMD ["uv", "run", "--no-dev", "server.py"]
