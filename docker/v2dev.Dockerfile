# Slankt udviklingsimage til API v2 på SQLite (uden ODBC-driver til SQL Server).
FROM python:3.11-slim
COPY --from=ghcr.io/astral-sh/uv:0.13.4 /uv /bin/uv
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_LINK_MODE=copy \
    PATH="/app/.venv/bin:$PATH"
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-install-project --no-cache
COPY alembic.ini ./
COPY app ./app
COPY migrations ./migrations
COPY scripts/seed_v2_demo.py ./scripts/seed_v2_demo.py
COPY scripts/mock_spiff/forms.py ./scripts/mock_spiff/forms.py
COPY docker/v2dev-entrypoint.sh /usr/local/bin/v2dev-entrypoint.sh
# /data er en navngiven volume; containerens bruger sættes i compose.
RUN mkdir -p /data && chmod 1777 /data && chmod 755 /usr/local/bin/v2dev-entrypoint.sh
EXPOSE 8000
CMD ["/usr/local/bin/v2dev-entrypoint.sh"]
