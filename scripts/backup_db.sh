#!/usr/bin/env bash
# Copia de seguridad de la base de datos (formato custom de pg_dump).
#
# Uso:
#   scripts/backup_db.sh [contenedor_db] [carpeta_destino]     # con Docker (local)
#   DIRECT=1 scripts/backup_db.sh - [carpeta_destino]          # sin Docker (servidor):
#       usa pg_dump y DB_NAME, DB_USER, DB_PASSWORD, DB_HOST, DB_PORT del .env
#   Por defecto: fondo_inversion-db y .local/backups (fuera de git).
#
# Restaurar (CUIDADO: sobrescribe la base de datos):
#   docker exec -i <contenedor_db> sh -c 'pg_restore -U "$POSTGRES_USER" -d "$POSTGRES_DB" --clean --if-exists' < copia.dump
#
# Programar a diario (crontab -e):
#   0 3 * * * /ruta/al/proyecto/scripts/backup_db.sh >> /ruta/al/proyecto/.local/backups/backup.log 2>&1
set -euo pipefail

CONTAINER="${1:-fondo_inversion-db}"
DEST="${2:-$(cd "$(dirname "$0")/.." && pwd)/.local/backups}"
KEEP="${KEEP:-30}"

mkdir -p "$DEST"
chmod 700 "$DEST"
FILE="$DEST/fondo_$(date +%Y%m%d_%H%M%S).dump"

if [ "${DIRECT:-0}" = "1" ]; then
    ENV_FILE="$(cd "$(dirname "$0")/.." && pwd)/.env"
    # shellcheck disable=SC1090
    [ -f "$ENV_FILE" ] && set -a && . "$ENV_FILE" && set +a
    PGPASSWORD="${DB_PASSWORD:-}" pg_dump -h "${DB_HOST:-localhost}" -p "${DB_PORT:-5432}" \
        -U "$DB_USER" -d "$DB_NAME" -Fc > "$FILE.tmp"
else
    docker exec "$CONTAINER" sh -c 'pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Fc' > "$FILE.tmp"
fi
mv "$FILE.tmp" "$FILE"
chmod 600 "$FILE"

# Conserva solo las ultimas $KEEP copias.
ls -1t "$DEST"/fondo_*.dump 2>/dev/null | tail -n +"$((KEEP + 1))" | xargs -r rm --

echo "$(date '+%F %T') Copia creada: $FILE ($(du -h "$FILE" | cut -f1))"
