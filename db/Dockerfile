# PostgreSQL с поддержкой пары primary + standby (этап 5).
# Из этого же образа запускаются pg-failover (переключение) и pg-backup (копии).
FROM postgres:16-alpine

COPY ha-entrypoint.sh pg-failover.sh pg-backup.sh /usr/local/bin/
COPY 00-replication.sh /docker-entrypoint-initdb.d/00-replication.sh
COPY init.sql /docker-entrypoint-initdb.d/01-init.sql
RUN sed -i 's/\r$//' /usr/local/bin/ha-entrypoint.sh /usr/local/bin/pg-failover.sh /usr/local/bin/pg-backup.sh /docker-entrypoint-initdb.d/* \
    && chmod +x /usr/local/bin/ha-entrypoint.sh /usr/local/bin/pg-failover.sh /usr/local/bin/pg-backup.sh

ENTRYPOINT ["ha-entrypoint.sh"]
# wal_log_hints нужен для pg_rewind; wal_keep_size — запас журнала для отставшей реплики
CMD ["postgres", "-c", "wal_log_hints=on", "-c", "wal_keep_size=256MB", "-c", "hot_standby=on"]
