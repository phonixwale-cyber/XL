#!/bin/sh
# Apply database migrations, then start the bot.
set -e
echo "Applying database migrations..."
attempt=0
until alembic upgrade head; do
  attempt=$((attempt + 1))
  if [ "$attempt" -ge 10 ]; then
    echo "Migrations failed after $attempt attempts" >&2
    exit 1
  fi
  echo "Database not ready yet, retrying in 3s..."
  sleep 3
done
exec "$@"
