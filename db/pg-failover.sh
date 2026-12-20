#!/bin/sh
# =====================================================================
# ЭТАП 5. Автоматическое переключение на standby (failover).
#
# Каждые CHECK_INTERVAL секунд проверяет оба узла PostgreSQL.
# Если primary нет FAIL_LIMIT проверок подряд, а standby жив, —
# повышает standby до primary командой SELECT pg_promote().
# Сервисы подключаются строкой с двумя узлами и target_session_attrs=read-write,
# поэтому сами начинают работать с новым primary.
# =====================================================================
NODES="${PG_NODES:-postgres-1 postgres-2}"
INTERVAL="${CHECK_INTERVAL:-2}"
LIMIT="${FAIL_LIMIT:-3}"
export PGPASSWORD="$POSTGRES_PASSWORD"
U="$POSTGRES_USER"
DB="$POSTGRES_DB"

log() { echo "[pg-failover] $*"; }

state() {
    r=$(psql "host=$1 port=5432 user=$U dbname=$DB connect_timeout=2" -tAc "select pg_is_in_recovery()" 2>/dev/null) || { echo down; return; }
    if [ "$r" = "f" ]; then echo primary; else echo standby; fi
}

log "слежу за узлами: $NODES (проверка каждые ${INTERVAL} с, переключение после $LIMIT неудач)"
fails=0
last=""
while true; do
    primaries=""
    standbys=""
    status=""
    for n in $NODES; do
        s=$(state "$n")
        status="$status $n=$s"
        [ "$s" = "primary" ] && primaries="$primaries $n"
        [ "$s" = "standby" ] && standbys="$standbys $n"
    done
    if [ "$status" != "$last" ]; then
        log "состояние:$status"
        last="$status"
    fi

    if [ -n "$primaries" ]; then
        fails=0
        if [ "$(echo $primaries | wc -w)" -gt 1 ]; then
            log "КРИТИЧНО: несколько primary одновременно (split-brain):$primaries"
        fi
    else
        fails=$((fails + 1))
        log "primary недоступен ($fails/$LIMIT)"
        if [ "$fails" -ge "$LIMIT" ]; then
            target=$(echo $standbys | awk '{print $1}')
            if [ -n "$target" ]; then
                log "ПЕРЕКЛЮЧЕНИЕ: повышаю $target до primary"
                psql "host=$target port=5432 user=$U dbname=$DB connect_timeout=2" -tAc "select pg_promote()" >/dev/null 2>&1 \
                    && log "$target теперь PRIMARY" \
                    || log "не удалось повысить $target"
            else
                log "нет живого standby, переключаться не на что"
            fi
            fails=0
        fi
    fi
    sleep "$INTERVAL"
done
