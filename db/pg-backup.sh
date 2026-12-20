#!/bin/sh
# =====================================================================
# ЭТАП 5. Резервное копирование и восстановление PostgreSQL.
#
# Команды (docker compose exec pg-backup pg-backup.sh <команда>):
#   backup            — сделать копию сейчас (файл в папке backups/ проекта)
#   list              — список копий
#   restore <файл>    — восстановить базу из копии
#   daemon            — (при старте контейнера) копия каждые BACKUP_INTERVAL секунд
# Копия снимается с текущего primary: строка подключения содержит оба узла
# и target_session_attrs=read-write.
# =====================================================================
set -e
export PGPASSWORD="$POSTGRES_PASSWORD"
DSN="host=postgres-1,postgres-2 port=5432,5432 user=$POSTGRES_USER dbname=$POSTGRES_DB target_session_attrs=read-write connect_timeout=3"
DIR=/backups
KEEP="${BACKUP_KEEP:-10}"
INTERVAL="${BACKUP_INTERVAL:-21600}"

log() { echo "[pg-backup] $*"; }

backup() {
    file="$DIR/shop_$(date +%Y%m%d_%H%M%S).dump"
    # пишем во временный файл: при ошибке (например, во время переключения) не остаётся битой копии
    if ! pg_dump "$DSN" -Fc -f "$file.tmp"; then
        rm -f "$file.tmp"
        log "ошибка: копия не создана"
        return 1
    fi
    mv "$file.tmp" "$file"
    log "копия создана: $(basename "$file") ($(du -h "$file" | cut -f1))"
    # храним только последние KEEP копий
    ls -1t "$DIR"/shop_*.dump 2>/dev/null | tail -n +"$((KEEP + 1))" | xargs -r rm -f
}

restore() {
    name="${1:?укажите файл копии, например: restore shop_20261218_120000.dump}"
    file="$name"
    [ -f "$file" ] || file="$DIR/$(basename "$name")"
    [ -f "$file" ] || { log "файл не найден: $name"; exit 1; }
    log "восстанавливаю базу из $(basename "$file")..."
    pg_restore -d "$DSN" --clean --if-exists --no-owner "$file"
    log "восстановление завершено"
}

case "${1:-}" in
    backup)  backup ;;
    list)    ls -lh "$DIR" ;;
    restore) restore "$2" ;;
    daemon)
        log "автоматическая копия каждые $INTERVAL с, храню последние $KEEP"
        until pg_isready -d "$DSN" >/dev/null 2>&1; do sleep 3; done
        sleep 20
        while true; do backup || log "ошибка резервного копирования"; sleep "$INTERVAL"; done ;;
    *) echo "Использование: pg-backup.sh backup | list | restore <файл>"; exit 1 ;;
esac
