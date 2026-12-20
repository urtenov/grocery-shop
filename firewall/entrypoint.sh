#!/bin/sh
# Запуск firewall-контейнера: применяем правила и остаёмся работать,
# чтобы через "docker compose exec" можно было смотреть и менять правила.
fw apply
trap 'exit 0' TERM INT
while true; do
    sleep 3600 &
    wait $!
done
