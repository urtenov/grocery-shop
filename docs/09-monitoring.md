# Этап 9. Технический мониторинг: Prometheus + Grafana

## 1. Как устроено

```
 сервисы магазина ── /metrics ─┐
 node-exporter (Linux) ────────┤
 postgres-exporter-1, -2 ──────┤
 redis-exporter ───────────────┼──► Prometheus ──► Grafana (графики)
 nginx-exporter (шлюз) ────────┤    :9090           :3000
 HAProxy (встроенный /metrics) ┤      │
 RabbitMQ ×3 (плагин :15692) ──┘      └── правила тревог (alerts.yml)
```

**Prometheus** работает по pull-модели: каждые 15 секунд сам обходит все цели и забирает страницу
`/metrics` (текст вида `имя_метрики{метки} значение`). Хранит историю 7 дней.
**Grafana** берёт данные из Prometheus и рисует дашборд. Источники данных и дашборд подключаются
автоматически при старте (папка `monitoring/grafana/provisioning`), руками ничего настраивать не нужно.

Prometheus и экспортёры живут в отдельном сегменте **mon** (10.20.4.0/24). Чтобы собирать метрики,
Prometheus подключён ещё к app (10.20.2.40) и data (10.20.3.40), но firewall каждого сервиса
пропускает его только на порт метрик (правила «prometheus -> ... /metrics» в `firewall/rules`).

| Что | Адрес | Вход |
|---|---|---|
| Prometheus | http://localhost:9090 (Status → Targets, Alerts, Graph) | без пароля, только с этого компьютера |
| Grafana | http://localhost:3000 | admin / admin123 |

## 2. Встроенные метрики: все компоненты системы

| Job в Prometheus | Компонент | Откуда метрики | Примеры метрик |
|---|---|---|---|
| `node` | Linux (хост Docker) | node-exporter | `node_cpu_seconds_total`, `node_memory_MemAvailable_bytes`, `node_network_receive_bytes_total`, `node_filesystem_avail_bytes` |
| `postgres` | PostgreSQL postgres-1, postgres-2 | postgres-exporter (по одному на узел) | `pg_up`, `pg_replication_is_replica` (кто master), `pg_stat_database_numbackends`, `pg_stat_database_xact_commit`, `pg_database_size_bytes` |
| `redis` | Redis | redis-exporter | `redis_up`, `redis_memory_used_bytes`, `redis_connected_clients`, `redis_commands_processed_total`, `redis_db_keys` |
| `rabbitmq` | RabbitMQ ×3 | встроенный плагин `rabbitmq_prometheus` (порт 15692) | `rabbitmq_queue_messages_ready{queue="order.created"}`, `rabbitmq_connections`, `rabbitmq_global_messages_received_total` |
| `haproxy` | HAProxy (catalog-lb) | встроенный экспортёр HAProxy (`/metrics` на порту 8404) | `haproxy_server_status{server="catalog-2",state="UP"}`, `haproxy_server_sessions_total` |
| `nginx` | шлюз nginx | nginx-exporter читает страницу `stub_status` (порт 8081, открыт только экспортёру) | `nginx_connections_active`, `nginx_http_requests_total` |
| `shop-services` | 7 наших сервисов | код сервисов (`prometheus_client`) | см. раздел 3 |
| `prometheus`, `grafana` | сами системы мониторинга | встроенные `/metrics` | `prometheus_tsdb_head_series`, `grafana_http_request_duration_seconds` |

Всего 18 целей. Все должны быть в состоянии **UP** на странице http://localhost:9090/targets.

## 3. Свои метрики приложения

Библиотека `prometheus_client` в каждом сервисе. Страница `/metrics` на порту 8000
(у notification-service — отдельный маленький HTTP-сервер на 8000, потому что сам он не веб-сервис).

| Метрика | Тип | Сервис | Что показывает |
|---|---|---|---|
| `http_requests_total{service, method, path, status}` | Counter | catalog, cart, order, auth | число HTTP-запросов (по шаблону пути и коду ответа) |
| `http_request_duration_seconds{service, method, path}` | Histogram | catalog, cart, order, auth | время обработки запроса → 95-й перцентиль на дашборде |
| `shop_orders_total{status="created" / "rejected"}` | Counter | order | оформленные и отклонённые (нехватка товара) заказы |
| `shop_order_amount_rub_total` | Counter | order | выручка магазина, руб. |
| `shop_events_published_total{result="ok" / "error"}` | Counter | order | события `order.created`, отправленные в RabbitMQ / неудачные |
| `catalog_cache_requests_total{result="hit" / "miss"}` | Counter | catalog | список товаров из кэша Redis или из PostgreSQL → % попаданий в кэш |
| `shop_product_stock{product}` | Gauge | catalog | остаток каждого товара на складе |
| `shop_cart_items_added_total` | Counter | cart | сколько товаров положили в корзины |
| `shop_logins_total{result="success" / "failure" / "blocked"}` | Counter | auth | попытки входа |
| `shop_access_denied_total{permission}` | Counter | auth | отказы RBAC: у пользователя нет нужного права |
| `shop_notifications_sent_total` | Counter | notification | отправленные уведомления о заказах |

Типы метрик: **Counter** только растёт (на графике берём скорость: `rate()` / `increase()`),
**Gauge** — текущее значение (может расти и падать), **Histogram** — распределение по интервалам (корзинам),
из него считается перцентиль.

Запросы Prometheus к `/metrics` и проверки HAProxy `/health` в `http_requests_total` не считаются,
иначе они забили бы статистику.

Как это выглядит в коде (order-service):
```python
ORDERS = Counter("shop_orders_total", "Заказы", ["status"])
REVENUE = Counter("shop_order_amount_rub_total", "Сумма оформленных заказов, руб.")
...
ORDERS.labels("created").inc()
REVENUE.inc(total)
```

## 4. Дашборд Grafana «Продуктовый магазин — мониторинг»

Открывается сразу после входа в Grafana (папка «Магазин»). Обновляется каждые 10 секунд.

1. **Состояние системы** — сколько компонентов работает, сколько не отвечает, сколько тревог,
   какой узел PostgreSQL сейчас master, сколько узлов RabbitMQ; плитка UP/DOWN для каждой из 18 целей.
2. **Магазин** — заказы, выручка, отклонённые заказы, % попаданий в кэш, входы в систему, остатки на складе.
3. **HTTP** — запросы в секунду, время ответа (95-й перцентиль), ошибки 4xx/5xx, распределение запросов
   по трём копиям каталога (видно балансировку HAProxy).
4. **Шлюз и HAProxy** — запросы и соединения nginx, состояние копий каталога, сессии по серверам.
5. **Данные** — PostgreSQL (подключения, транзакции, размер базы), Redis (память, команды, клиенты),
   RabbitMQ (сообщения в очереди, скорость, соединения).
6. **Linux** — процессор, память, сеть.
7. **Безопасность** (из Elasticsearch, этап 10) — заблокированные запросы 403/429 и журнал событий безопасности.

## 5. Правила тревог (monitoring/prometheus/alerts.yml)

Видны на http://localhost:9090/alerts. Состояния: inactive (всё хорошо) → pending (условие выполняется,
ждём) → firing (тревога).

| Тревога | Условие | Важность |
|---|---|---|
| TargetDown | любая цель не отвечает 30 с | critical |
| PostgresDown | экспортёр не может подключиться к узлу | critical |
| NoPostgresPrimary | ни один узел не в роли master 30 с | critical |
| RedisDown | Redis недоступен | critical |
| HAProxyBackendServerDown | HAProxy исключил копию каталога | warning |
| RabbitMQNodeMissing | в кластере меньше 3 узлов | warning |
| HighErrorRate | больше 0.1 ответа 5xx в секунду | warning |
| SlowResponses | 95% запросов дольше 1 с | warning |
| RabbitMQEventsFailing | события заказов не уходят в брокер | warning |
| HostHighCpu / HostLowMemory | CPU > 90% / свободной памяти < 10% | warning |
| LowStock | товара на складе меньше 5 шт. | info |

## 6. Демонстрация (PowerShell, папка проекта)

**1. Все цели собираются.** http://localhost:9090/targets — 18 целей, все **UP**.
В Graph ввести `up` → Execute: таблица со значением 1 для каждого компонента.

**2. Встроенные метрики.** В Graph по очереди:
```
pg_replication_is_replica          # 0 — master, 1 — standby
redis_memory_used_bytes
rabbitmq_queue_messages_ready
haproxy_server_status{state="UP"}
nginx_connections_active
100 * (1 - avg(rate(node_cpu_seconds_total{mode="idle"}[1m])))
```

**3. Свои метрики.** Оформить 2–3 заказа на https://localhost:8443, затем в Graph: `shop_orders_total`,
`shop_order_amount_rub_total`. Посмотреть «сырую» страницу метрик сервиса:
```
docker compose exec prometheus wget -qO- http://10.20.2.23:8000/metrics
```
В Grafana на дашборде выросли «Заказов оформлено» и «Выручка».

**4. Падение сервиса.**
```
docker compose stop catalog-2
```
Через 15–30 с: на дашборде плитка catalog-2 красная (DOWN), «Не отвечают: 1», HAProxy показывает catalog-2 DOWN;
на http://localhost:9090/alerts тревоги **TargetDown** и **HAProxyBackendServerDown** в состоянии firing.
Вернуть:
```
docker compose start catalog-2
docker compose restart fw-catalog-2
```

**5. Мониторинг тоже защищён firewall.** Убрать правило для Prometheus у корзины:
```
docker compose exec fw-cart fw revoke prometheus
```
Через 15 с цель cart-service на /targets — DOWN (`context deadline exceeded`): Prometheus больше не пускают.
Вернуть: `docker compose exec fw-cart fw restore`.

**6. Под нагрузкой.** `docker compose run --rm loadtest` — на дашборде растут запросы в секунду,
на графике «Балансировка» три копии каталога получают примерно поровну.

**7. Аварийное переключение PostgreSQL** (этап 5) видно на плитке «Master PostgreSQL»:
`docker compose kill postgres-1` — через несколько секунд master становится postgres-2.

## 7. Полезное

* Перечитать конфигурацию Prometheus без перезапуска: `curl.exe -X POST http://localhost:9090/-/reload`.
* Проверить файл: `docker compose exec prometheus promtool check config /etc/prometheus/prometheus.yml`.
* Дашборд можно менять прямо в Grafana; чтобы сохранить изменения в проект — Share → Export → JSON
  и заменить `monitoring/grafana/dashboards/grocery-shop.json`.
