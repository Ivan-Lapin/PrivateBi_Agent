#!/usr/bin/env bash
# Восстановление: scripts/restore.sh backups/appdb_YYYYmmdd_HHMMSS.dump [pbi_data_YYYYmmdd_HHMMSS.tar.gz]
# ВНИМАНИЕ: откатывает БД и файлы к состоянию бэкапа — данные, созданные после, пропадут.
set -euo pipefail
cd "$(dirname "$0")/.."
DUMP="${1:?Укажите дамп: scripts/restore.sh backups/appdb_...dump [pbi_data_...tar.gz]}"
TAR="${2:-}"
DB_USER="$(grep -E '^PBI_DB_USER=' .env | cut -d= -f2 || true)"; DB_USER="${DB_USER:-privatebi}"
DB_NAME="$(grep -E '^PBI_DB_NAME=' .env | cut -d= -f2 || true)"; DB_NAME="${DB_NAME:-privatebi}"

echo "[1/4] Останавливаем backend и frontend"
docker compose stop frontend backend

echo "[2/4] Восстанавливаем БД приложения из $DUMP"
docker compose exec -T appdb pg_restore --clean --if-exists --no-owner -U "$DB_USER" -d "$DB_NAME" < "$DUMP"

if [ -n "$TAR" ]; then
  VOL="$(docker volume ls -q --filter name=pbi_data | head -1)"
  echo "[3/4] Восстанавливаем файлы данных из $TAR (volume $VOL)"
  docker run --rm -v "$VOL":/data -v "$PWD/backups":/backup alpine sh -c 'rm -rf /data/* && tar xzf "/backup/'"$(basename "$TAR")"'" -C /data'
else
  echo "[3/4] Архив pbi_data не указан — текущие файлы импортов оставлены как есть"
fi

echo "[4/4] Поднимаем сервисы"
docker compose start backend frontend
sleep 10
curl -sS "http://localhost:${PBI_HTTP_PORT:-8090}/api/health"; echo
echo "Готово."
