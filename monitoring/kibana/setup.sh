#!/bin/sh
# Один раз настраивает Kibana (этап 10): представления данных и готовые поиски.
# Запускается контейнером kibana-setup; повторный запуск ничего не ломает (override / overwrite).
K=http://kibana:5601
H="kbn-xsrf: true"
J="Content-Type: application/json"

echo "[kibana-setup] жду, пока Kibana запустится..."
i=0
until curl -s "$K/api/status" | grep -q '"level":"available"'; do
    i=$((i+1)); [ $i -gt 90 ] && echo "[kibana-setup] Kibana не ответила за 7 минут, пробую всё равно" && break
    sleep 5
done
sleep 5

post() {  # post <адрес> <файл>
    code=$(curl -s -o /tmp/resp -w "%{http_code}" -X POST "$K$1" -H "$H" -H "$J" --data-binary "@/setup/$2")
    echo "[kibana-setup] $2 -> HTTP $code"
    [ "$code" -lt 300 ] || cat /tmp/resp; echo
}

post /api/data_views/data_view dataview-logs.json
post /api/data_views/data_view dataview-alerts.json
curl -s -o /dev/null -X POST "$K/api/data_views/default" -H "$H" -H "$J" -d '{"data_view_id":"shop-logs","force":true}'
for s in security failures blocked all; do
    post "/api/saved_objects/search/shop-$s?overwrite=true" "search-$s.json"
done
echo "[kibana-setup] готово: http://localhost:5601 -> Discover"
