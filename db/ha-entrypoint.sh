#!/bin/sh
# =====================================================================
# ЭТАП 5. Запуск узла PostgreSQL в паре primary (master) + standby.
#
# Обёртка над стандартным docker-entrypoint.sh образа postgres.
# Перед запуском базы решает, кем будет этот узел:
#   * пустой каталог данных, второй узел уже primary -> копируем данные с него
#     (pg_basebackup) и стартуем как standby (горячий резерв);
#   * пустой каталог, узел назначен standby -> ждём, пока второй станет primary;
#   * пустой каталог, узел назначен primary -> обычный первый запуск (initdb + init.sql);
#   * данные есть, но второй узел уже primary (этот узел — бывший master после
#     переключения) -> pg_rewind и возвращение в кластер как standby.
#     Так не бывает двух master одновременно (split-brain).
# =====================================================================
set -e

PGDATA="${PGDATA:-/var/lib/postgresql/data}"
PEER="${PG_PEER:?переменная PG_PEER (второй узел) не задана}"
ROLE="${PG_INITIAL_ROLE:-primary}"
NODE="$(hostname)"
export PGPASSWORD="$POSTGRES_PASSWORD"
U="$POSTGRES_USER"
DB="$POSTGRES_DB"

log() { echo "[ha $NODE] $*"; }

# Выполнить команду от пользователя postgres (в образе alpine — su-exec)
as_pg() {
    if command -v su-exec >/dev/null 2>&1; then su-exec postgres "$@"; else gosu postgres "$@"; fi
}

# Состояние второго узла: primary / standby / down
peer_state() {
    r=$(psql "host=$PEER port=5432 user=$U dbname=$DB connect_timeout=2" -tAc "select pg_is_in_recovery()" 2>/dev/null) || { echo down; return; }
    if [ "$r" = "f" ]; then echo primary; else echo standby; fi
}

# Настроить узел как standby, который читает журнал (WAL) с второго узла
make_standby_config() {
    touch "$PGDATA/standby.signal"
    echo "primary_conninfo = 'host=$PEER port=5432 user=$U password=$POSTGRES_PASSWORD application_name=$NODE'" >> "$PGDATA/postgresql.auto.conf"
    chown postgres:postgres "$PGDATA/standby.signal" "$PGDATA/postgresql.auto.conf"
}

# Полная копия данных с primary
basebackup() {
    log "копирую данные с $PEER (pg_basebackup)..."
    find "$PGDATA" -mindepth 1 -delete
    as_pg pg_basebackup -h "$PEER" -p 5432 -U "$U" -D "$PGDATA" -X stream -c fast
    make_standby_config
    log "копия готова, узел запустится как STANDBY"
}

mkdir -p "$PGDATA"
chown postgres:postgres "$PGDATA"
chmod 700 "$PGDATA"

if [ ! -s "$PGDATA/PG_VERSION" ]; then
    # ---------- Первый запуск узла: данных нет ----------
    state=$(peer_state)
    if [ "$state" = "primary" ]; then
        basebackup
    elif [ "$ROLE" = "standby" ]; then
        log "жду, пока $PEER станет primary..."
        until [ "$(peer_state)" = "primary" ]; do sleep 2; done
        basebackup
    else
        log "первый запуск: создаю новую базу, узел будет PRIMARY"
    fi
elif [ ! -f "$PGDATA/standby.signal" ]; then
    # ---------- Данные есть, узел был primary ----------
    state=$(peer_state)
    if [ "$state" = "primary" ]; then
        log "ВНИМАНИЕ: $PEER уже primary. Этот узел — бывший master, возвращаю его в кластер как standby"
        # после аварийного завершения базу надо довести до согласованного состояния
        as_pg postgres --single -D "$PGDATA" -c listen_addresses='' -c wal_log_hints=on template1 </dev/null >/dev/null 2>&1 || true
        if as_pg pg_rewind -D "$PGDATA" --source-server="host=$PEER port=5432 user=$U dbname=$DB" --progress; then
            make_standby_config
            log "pg_rewind выполнен, узел запустится как STANDBY"
        else
            log "pg_rewind не удался, делаю полную копию"
            basebackup
        fi
    else
        log "второй узел: $state. Запускаюсь как PRIMARY"
    fi
else
    log "запускаюсь как STANDBY (реплика $PEER)"
fi

exec docker-entrypoint.sh "$@"
