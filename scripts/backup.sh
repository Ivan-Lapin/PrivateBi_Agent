#!/usr/bin/env bash
# Бэкап: БД приложения (pg_dump), файлы импортов (volume pbi_data), .env
set -euo pipefail
cd "$(dirname "$0")/.."
STAMP="$(date +%Y%m%d_%H%M%S)"
mkdir -p backups
DB_USER="$(grep -E '^PBI_DB_USER=' .env | cut -d= -f2 || true)"; DB_USER="${DB_USER:-privatebi}"
DB_NAME="$(grep -E '^PBI_DB_NAME=' .env | cut -d= -f2 || true)"; DB_NAME="${DB_NAME:-privatebi}"
VOL="$(docker volume ls -q --filter name=pbi_data | head -1)"
[ -n "$VOL" ] || { echo "volume pbi_data не найден — приложение запущено?"; exit 1; }

docker compose exec -T appdb pg_dump -U "$DB_USER" -d "$DB_NAME" -Fc > "backups/appdb_${STAMP}.dump"
docker run --rm -v "$VOL":/data:ro -v "$PWD/backups":/backup alpine tar czf "/backup/pbi_data_${STAMP}.tar.gz" -C /data .
cp .env "backups/env_${STAMP}.backup"
echo "Бэкап готов:"
echo "  backups/appdb_${STAMP}.dump"
echo "  backups/pbi_data_${STAMP}.tar.gz  (volume: $VOL)"
echo "  backups/env_${STAMP}.backup  — содержит секреты, храните защищённо"
