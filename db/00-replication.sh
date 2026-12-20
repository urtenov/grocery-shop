#!/bin/sh
# Выполняется один раз при создании базы на первом primary.
# 1) Разрешаем подключения для репликации (их используют standby и pg_rewind).
echo "host replication all all scram-sha-256" >> "$PGDATA/pg_hba.conf"
# 2) Настройки репликации пишем в postgresql.conf, чтобы они действовали при любом запуске:
#    wal_log_hints нужен для pg_rewind, wal_keep_size — запас журнала для отставшего узла.
cat >> "$PGDATA/postgresql.conf" <<CONF
wal_log_hints = on
wal_keep_size = 256MB
hot_standby = on
CONF
