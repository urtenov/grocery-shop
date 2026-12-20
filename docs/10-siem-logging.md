# Этап 10. Мониторинг информационной безопасности: ELK

## 1. Как устроено

```
 все контейнеры ──(драйвер журналов gelf, UDP 12201)──► Logstash ──► Elasticsearch ──► Kibana :5601
 (сервисы, БД, брокер, шлюз,                            разбор,     хранение,          поиск, просмотр
  WAF, firewall, мониторинг)                            метки       индекс в день
                                                                         │
                                                                         └──► ElastAlert2: АЛЕРТ и ВАРНИНГ
```

* **E — Elasticsearch** хранит логи: каждый день — новый индекс `shop-logs-ГГГГ.ММ.ДД`.
* **L — Logstash** принимает логи, разбирает их и добавляет поля (`monitoring/logstash/pipeline/shop.conf`).
* **K — Kibana** — поиск и просмотр логов, готовые сохранённые поиски для ИБ.
* **ElastAlert2** раз в 10 секунд выполняет правила из `monitoring/elastalert/rules` и поднимает
  алерт или варнинг.

Все компоненты ELK в сегменте **mon** (10.20.4.0/24), их веб-адреса открыты только с этого компьютера.

| Что | Адрес |
|---|---|
| Kibana | http://localhost:5601 → Discover |
| Elasticsearch (API) | http://localhost:9200 |
| Grafana, раздел «Безопасность» | http://localhost:3000 |

## 2. Экспорт логов из всех компонентов

Агента в каждый контейнер ставить не нужно: в `docker-compose.yml` у **каждого** сервиса указан
общий блок `x-logging`:

```yaml
x-logging: &logging
  driver: gelf                              # формат Graylog Extended Log Format
  options:
    gelf-address: "udp://127.0.0.1:12201"   # Logstash
    labels: com.docker.compose.service      # имя сервиса попадёт в поле service
```

Docker сам отправляет каждую строку, которую контейнер пишет в stdout/stderr, в Logstash.
Так собираются логи всех компонентов: микросервисов, PostgreSQL и pg-failover, Redis, RabbitMQ,
HAProxy, шлюза nginx с WAF ModSecurity, firewall-контейнеров, Prometheus, Grafana и экспортёров.
Исключение — сами Elasticsearch, Logstash и Kibana: их логи не отправляются по кругу в себя.
Команда `docker compose logs` продолжает работать (Docker хранит локальную копию).

Что делает Logstash с каждой записью:

| Поле / метка | Откуда | Пример |
|---|---|---|
| `service` | имя сервиса в compose | `gateway`, `catalog-2`, `postgres-1` |
| `level` | уровень из текста записи | `INFO`, `WARNING`, `ERROR` |
| `http.*` + метка `access` | журнал доступа шлюза в JSON | `http.remote_addr`, `http.status`, `http.uri`, `http.user_agent` |
| метки `blocked`, `security` | шлюз ответил 403 или 429 | ACL, WAF, лимит запросов |
| `waf.rule_id`, `waf.msg`, `waf.client` + метки `waf`, `security` | сообщение ModSecurity | `2001`, `WAF: SQL injection attempt`, `10.20.1.99` |
| `acl.client` + метки `acl`, `security` | отказ по списку доступа nginx | `10.20.1.66` |
| метки `auth`, `security` | auth-service / каталог: неудачный вход, вход заблокированного, отказ RBAC | |
| метка `failure` | потеря связи с PostgreSQL / Redis / RabbitMQ, переключение PostgreSQL, HAProxy исключил сервер | |

Проверки `/health` от HAProxy и запросы `/metrics` от Prometheus Logstash отбрасывает: это служебный шум.

## 3. Kibana: готовые поиски

Контейнер `kibana-setup` при старте создаёт представления данных и сохранённые поиски.
В Kibana: ☰ → **Discover** → **Open**:

| Поиск | Запрос (KQL) |
|---|---|
| ИБ: события безопасности (WAF, ACL, входы, RBAC) | `tags:security` |
| Сбои компонентов (ERROR и потеря связи) | `tags:failure or level:ERROR` |
| Шлюз: заблокированные запросы 403 / 429 | `service:gateway and http.status:(403 or 429)` |
| Все логи магазина | — |

Представление «Сработавшие алерты (ElastAlert)» (индекс `elastalert_status`) показывает историю
срабатываний правил. Примеры своих запросов: `service:postgres-*`, `waf.rule_id:2001`,
`http.remote_addr:"10.20.1.66"`, `level:ERROR and service:order-service`.

## 4. Алерт и варнинг

**Алерт** — сбой: что-то сломалось, пользователи уже получают ошибки. **Варнинг** — нештатная ситуация:
система работает, но происходит что-то подозрительное, на что надо посмотреть.

| | АЛЕРТ (сбой) | ВАРНИНГ (нештатная ситуация) |
|---|---|---|
| Файл | `rules/alert-service-failure.yaml` | `rules/warning-blocked-requests.yaml` |
| Что ищет | сообщения «Нет связи с PostgreSQL», «Нет связи с Redis», «Не удалось отправить событие в RabbitMQ», «ПЕРЕКЛЮЧЕНИЕ» (pg-failover), «is DOWN» (HAProxy) | ответы шлюза 403 / 429 |
| Когда срабатывает | первое же такое сообщение (1 событие за минуту) | 5 и больше заблокированных запросов с **одного** IP за минуту |
| Группировка | отдельно по каждому сервису (`query_key: service`) | отдельно по каждому IP (`query_key: http.remote_addr`) |
| Повтор | не чаще раза в минуту | не чаще раза в 2 минуты |
| Пример причины | упал Redis, firewall закрыл доступ к базе, упал master PostgreSQL | сканирование, перебор, атака SQL-инъекциями, адрес из блок-листа |

Куда приходит: в журнал ElastAlert (`docker compose logs elastalert`) и в индекс `elastalert_status`
(Kibana → «Сработавшие алерты»). Отправку в почту или Telegram можно добавить в тот же файл правила:
в списке `alert:` указать `email` или `telegram` и параметры подключения.

## 5. Демонстрация (PowerShell, папка проекта)

После `docker compose up -d` ELK запускается 1–2 минуты. Логи, отправленные до запуска Logstash, теряются
(UDP), поэтому для демонстрации делаем действия после того, как Kibana открылась.

**1. Логи собираются со всех компонентов.**
```
curl.exe http://localhost:9200/_cat/indices/shop-logs-*?v
```
В Kibana → Discover (представление «Логи магазина») слева поле `service` → **Visualize**:
видно, что записи приходят от gateway, catalog-1/2/3, postgres-1/2, rabbitmq-1/2/3, redis, haproxy и т. д.

**2. События безопасности.** Атаки из тестового клиента:
```
docker compose exec tester waf-test all
docker compose exec attacker curl -sk https://gateway/products
```
Discover → Open → «ИБ: события безопасности»: записи с метками `waf` (поля `waf.rule_id`, `waf.msg`),
`acl` (адрес 10.20.1.66), `blocked` (429 — превышен лимит).

**3. ВАРНИНГ.** `waf-test all` из шага 2 даёт больше 5 ответов 403/429 с адреса 10.20.1.99 за минуту.
Через 10–20 секунд:
```
docker compose logs elastalert | Select-String "ВАРНИНГ" -Context 0,4
```
Видно: «ВАРНИНГ (нештатная ситуация): с адреса 10.20.1.99 за минуту заблокировано 5+ запросов».

**4. АЛЕРТ.** Остановить Redis и открыть каталог/корзину на сайте (или `/products` в Swagger):
```
docker compose stop redis
```
Сервисы пишут «Нет связи с Redis». Через 10–20 секунд:
```
docker compose logs elastalert | Select-String "АЛЕРТ" -Context 0,4
```
Вернуть:
```
docker compose start redis
docker compose restart fw-redis
```
Так же срабатывает при `docker compose kill postgres-1` (pg-failover пишет «primary недоступен»
и «ПЕРЕКЛЮЧЕНИЕ») и при остановке копии каталога (HAProxy пишет «is DOWN»).

**5. История срабатываний.** Kibana → Discover → представление «Сработавшие алерты (ElastAlert)»:
поля `rule_name`, `alert_time`, `match_body.service`, `match_body.http.remote_addr`.

## 6. Если что-то не так

* Kibana пустая → проверить, что индекс есть: `curl.exe http://localhost:9200/_cat/indices?v`;
  логи Logstash: `docker compose logs logstash`. Выбрать период «Last 15 minutes» справа вверху.
* Не хватает памяти (контейнеры ELK перезапускаются) → в Docker Desktop выделить 8 ГБ и больше
  (Windows: файл `%UserProfile%\.wslconfig`, строка `memory=10GB`, затем `wsl --shutdown`).
  Если ELK сейчас не нужен: `docker compose stop elasticsearch logstash kibana elastalert`.
* Изменили правило ElastAlert → `docker compose restart elastalert`.
  Изменили `shop.conf` → Logstash перечитает сам через несколько секунд.
