FROM ghcr.io/astral-sh/uv:0.13.13 AS uv
FROM python:3.12-slim AS backend

COPY --from=uv /uv /usr/local/bin/uv
WORKDIR /srv/backend
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev
COPY app ./app
ENV PATH="/srv/backend/.venv/bin:$PATH"

FROM backend AS test
RUN uv sync --locked
COPY tests ./tests

FROM backend AS runtime
