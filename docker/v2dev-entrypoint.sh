#!/bin/sh
# Start API v2 til udvikling: migrér, seed hvis databasen er tom, start uvicorn.
set -e
alembic upgrade head
python scripts/seed_v2_demo.py ${SPIFF_URL:+--spiff-url "$SPIFF_URL"} \
    ${BFF_KEY_OUT:+--bff-key-out "$BFF_KEY_OUT"}
exec uvicorn app.main:app --host 0.0.0.0 --port 8000 --no-access-log
