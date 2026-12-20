# Продуктовый интернет-магазин на микросервисах — итоговая версия

| Этап | Что сделано | Документ |
|---|---|---|
| 1–3 | Микросервисы, PostgreSQL, Redis, RabbitMQ, frontend, docker compose | этот файл |
| 4 | Сегментация сетей (dmz / app / data / mgmt) и firewall на iptables для каждого сервиса | [docs/04-network-firewall.md](docs/04-network-firewall.md) |
| 5 | PostgreSQL primary + standby с автоматическим переключением, кластер RabbitMQ из 3 узлов, резервные копии, MTBF/MTTR/SLO | [docs/05-reliability.md](docs/05-reliability.md) |
| 6 | Три копии catalog-service за HAProxy, нагрузочный тест Locust | [docs/06-load-balancing.md](docs/06-load-balancing.md) |
| 7 | RBAC (auth-service: пользователи, роли, токены), ACL по IP на шлюзе, весь трафик по HTTPS, замена и отзыв сертификатов | [docs/07-rbac-acl-tls.md](docs/07-rbac-acl-tls.md) |
| 8 | WAF ModSecurity: лимит 10 запросов/мин, SQL-инъекции, XSS, сканеры; процедура проверки | [docs/08-waf.md](docs/08-waf.md) |
| 9 | Prometheus + Grafana: метрики Linux, PostgreSQL, Redis, RabbitMQ, HAProxy, nginx и свои метрики сервисов; дашборд и тревоги | [docs/09-monitoring.md](docs/09-monitoring.md) |
| 10 | ELK (Elasticsearch, Logstash, Kibana): логи всех контейнеров, события ИБ; ElastAlert2 — алерт о сбое и варнинг о подозрительной активности | [docs/10-siem-logging.md](docs/10-siem-logging.md) |

Учебный проект: несколько микросервисов на Python (FastAPI), база данных PostgreSQL,
кэш Redis, брокер сообщений RabbitMQ и API gateway на nginx. Всё запускается одной командой
через Docker Compose.

## Компоненты

| Компонент | Роль | Адрес |
|---|---|---|
| `gateway` (nginx + ModSecurity) | Единая точка входа: HTTPS, ACL, WAF. `/` → frontend, `/products`, `/cart`, `/orders`, `/auth` → сервисы | **https://localhost:8443** (http://localhost:8080 перенаправляет) |
| `frontend` (nginx) | Веб-интерфейс магазина: каталог, корзина, заказы | https://localhost:8443 |
| `catalog-1..3` | Каталог товаров и остатки (три копии). PostgreSQL + кэш списка в Redis на 60 с | Swagger https://localhost:8443/catalog-api/docs |
| `catalog-lb` (HAProxy) | Балансировщик трёх копий каталога | статистика http://localhost:8404/stats |
| `cart-service` | Корзина покупателя. Хранится в Redis, живёт 24 часа | https://localhost:8443/cart-api/docs |
| `order-service` | Оформление заказа: резерв товаров, сохранение в PostgreSQL, событие в RabbitMQ | https://localhost:8443/order-api/docs |
| `auth-service` | Пользователи, роли, права (RBAC), выдача токенов. Администратор admin / admin123 | https://localhost:8443/auth-api/docs |
| `notification-service` | Слушает RabbitMQ и «отправляет письмо» о заказе (пишет в лог) | — |
| `postgres-1`, `postgres-2` | PostgreSQL: primary и standby с потоковой репликацией. Схема — `db/init.sql` | внутри Docker |
| `pg-failover` | Автоматически переключает на standby при падении primary | — |
| `pg-backup` | Резервные копии базы в папку `backups/` | — |
| `redis` | Кэш каталога и хранилище корзин | внутри Docker |
| `rabbitmq-1..3` | Кластер RabbitMQ, quorum-очередь `order.created` | http://localhost:15672, :15673, :15674 (guest / guest) |
| `certs` | Учебный удостоверяющий центр: выпуск, замена и отзыв сертификата шлюза | `docker compose run --rm certs show` |
| `fw-*` | Firewall каждого сервиса (iptables) | `docker compose exec fw-<имя> fw show` |
| `tester`, `attacker` | Тестовые клиенты в dmz: обычный и из блок-листа (проверки firewall, ACL, WAF) | `docker compose exec tester waf-test` |
| `loadtest` | Нагрузочный тест (запускается по команде) | `docker compose run --rm loadtest` |
| `prometheus` | Сбор метрик со всех компонентов, правила тревог | http://localhost:9090 |
| `grafana` | Дашборд «Продуктовый магазин — мониторинг» | http://localhost:3000 (admin / admin123) |
| `node-exporter`, `postgres-exporter-1/2`, `redis-exporter`, `nginx-exporter` | Метрики Linux, PostgreSQL, Redis, nginx для Prometheus | — |
| `elasticsearch`, `logstash`, `kibana` | Сбор, хранение и поиск логов всех контейнеров | Kibana http://localhost:5601 |
| `elastalert` | Алерт о сбое и варнинг о подозрительной активности по логам | `docker compose logs elastalert` |
| `kibana-setup` | Один раз создаёт в Kibana представления данных и готовые поиски | — |

Консоли RabbitMQ, HAProxy, Prometheus, Grafana и Kibana открываются только с этого компьютера. Браузер предупредит о сертификате
учебного центра: «Дополнительно» → «Перейти на сайт» (или установите `certs/ca.crt`, см. docs/07).

## Схема базы данных

Файл `db/init.sql`: таблицы `products`, `orders`, `order_items` и стартовые товары.
PostgreSQL выполняет его сам при первом запуске (файл смонтирован в `/docker-entrypoint-initdb.d/`).
Чтобы применить схему заново: `docker compose down -v`, затем `docker compose up`.
Посмотреть таблицы: `docker compose exec postgres-1 psql -U shop -d shop -c "\dt"`.

Операции с БД в catalog-service: `SELECT` (`GET /products`), `INSERT` (`POST /products`),
`UPDATE` (`PUT /products/{id}`, а также списание остатков при заказе), `DELETE` (`DELETE /products/{id}`).
После любого изменения кэш каталога в Redis сбрасывается.

## Как сервисы общаются

* **Синхронно (HTTP):** cart → catalog (проверка товара); order → cart (взять корзину),
  order → catalog (списать остатки), order → cart (очистить корзину). Все обращения к каталогу идут через HAProxy.
* **Асинхронно (RabbitMQ):** order публикует событие `order.created`, notification его читает.
  Order не ждёт отправки письма и сразу отвечает клиенту.

## Запуск

Нужен установленный и запущенный Docker Desktop. Если запущена старая версия проекта, сначала остановите её
(`docker compose down` в её папке), иначе будут заняты порты. В папке проекта:

```
docker compose up -d --build
```

Первый запуск скачивает образы (около 3 ГБ, вместе с ELK) и занимает 5–10 минут; кластер RabbitMQ
собирается ещё около минуты, сервисы ждут его автоматически, ELK запускается 1–2 минуты.
Docker Desktop должен иметь **не меньше 8 ГБ памяти** (Windows: файл `%UserProfile%\.wslconfig`,
строки `[wsl2]` и `memory=10GB`, затем `wsl --shutdown` и снова запустить Docker Desktop).
Состояние контейнеров: `docker compose ps`. Остановка: `docker compose down`.
Сбросить базу данных и все накопленные метрики и логи: `docker compose down -v`.

## Минимальные сценарии

**0. Веб-интерфейс.** Открыть https://localhost:8443: каталог, корзина, оформление заказа и список заказов.
Справа вверху видно, откуда пришёл каталог: из PostgreSQL или из кэша Redis, и за сколько миллисекунд.

**1. Просмотр каталога и кэш.** В https://localhost:8443/catalog-api/docs выполнить `GET /products` два раза подряд.
Первый ответ: `"source": "database (PostgreSQL)"`, около 500 мс. Второй: `"source": "cache (Redis)"`, около 1 мс.
Ключ в Redis: `docker compose exec redis redis-cli keys "*"`.

**2. Корзина.** В https://localhost:8443/cart-api/docs выполнить `POST /cart/{user_id}/items` с `user_id = 1`
и телом `{"product_id": 1, "quantity": 2}`, затем ещё раз с `{"product_id": 6, "quantity": 3}`.
`GET /cart/1` покажет корзину. В Redis: `docker compose exec redis redis-cli hgetall cart:1`.
Несуществующий товар (`product_id: 99`) вернёт ошибку 404.

**3. Оформление заказа и брокер.** В https://localhost:8443/order-api/docs выполнить `POST /orders`
с телом `{"user_id": 1}`. Ответ: заказ с суммой. Затем:
* `GET /products/1` в каталоге: остаток уменьшился на 2;
* `GET /cart/1`: корзина пуста;
* `docker compose logs notification-service`: «письмо» о заказе.

Наглядная проверка асинхронности: `docker compose stop notification-service`, оформить заказ,
в панели RabbitMQ (вкладка Queues) видно сообщение, ждущее в очереди `order.created`.
Потом `docker compose start notification-service`: сообщение обработается и очередь опустеет.

**4. Нехватка товара.** Добавить в корзину пользователя 2 товар 10 (гречка, на складе 3 шт.)
в количестве 5 и оформить заказ: ответ 409 «Недостаточно товара», остатки не изменились.

**5. Gateway.** Те же запросы через единую точку входа: https://localhost:8443/products,
https://localhost:8443/cart/1, https://localhost:8443/orders?user_id=1.

## Полезные команды

```
docker compose ps                         # какие контейнеры запущены
docker compose logs -f order-service      # логи одного сервиса в реальном времени
docker compose logs elastalert            # сработавшие АЛЕРТ / ВАРНИНГ (этап 10)
docker compose exec postgres-1 psql -U shop -d shop -c "SELECT * FROM orders;"
```

**6. Изменение и удаление товара.** В https://localhost:8443/catalog-api/docs выполнить `PUT /products/2`
с телом `{"name": "Кефир 2,5%, 900 мл", "category": "Молочные продукты", "price": 84.5, "stock": 15}`,
затем `DELETE /products/5`. `GET /products` покажет изменения (кэш сброшен, ответ из БД).
С этапа 7 изменение товаров требует права `products:write`: сначала войдите как admin
(https://localhost:8443/auth-api/docs → `POST /auth/login`, admin / admin123), скопируйте `access_token`
и нажмите **Authorize** в Swagger каталога (подробно — docs/07-rbac-acl-tls.md).
