# Этап 4. Сегментация сетей и межсетевой экран

## 1. Сегменты сети

Приложение разделено на пять изолированных Docker-сетей. Контейнер видит только те сегменты,
к которым подключён; трафик между разными сетями Docker блокирует сам.

| Сегмент | Подсеть | Назначение | Кто в нём |
|---|---|---|---|
| **dmz** | 10.20.1.0/24 | Всё, что обращено к пользователю | gateway .10, frontend .11, nginx-exporter .45, attacker .66, tester .99 |
| **app** | 10.20.2.0/24 | API микросервисов | gateway .10, catalog-1/2/3 .21/.26/.27, cart .22, order .23, auth .25, catalog-lb (HAProxy) .30, prometheus .40, loadtest .98 |
| **data** | 10.20.3.0/24, `internal` | Хранилища данных, без выхода в интернет | catalog-1/2/3, cart .22, order .23, notification .24, auth .25, postgres-1 .31, postgres-2 .34, pg-failover .35, pg-backup .38, redis .32, rabbitmq-1/2/3 .33/.36/.37, prometheus .40, postgres-exporter-1/2 .41/.42, redis-exporter .43 |
| **mon** | 10.20.4.0/24 | Мониторинг (этапы 9–10) | prometheus .40, node-exporter .44, nginx-exporter .45, grafana .46, elasticsearch .50, kibana .51, logstash .52, elastalert .53 |
| **mgmt** | 10.20.5.0/24 | Администрирование | rabbitmq-1/2/3 .33/.36/.37 (только веб-панели) |

Правило адресации: последнее число IP у контейнера одинаковое во всех сегментах (catalog — всегда .21).
Адрес `10.20.x.1` в каждой подсети — это шлюз Docker, то есть компьютер администратора (хост).

```
 Пользователь ──► :8443 gateway ──┬──► frontend                      (dmz)
                                  └──► catalog / cart / order         (app)
                                          │
                     catalog, cart, order, notification ──► postgres, redis, rabbitmq   (data)
 Администратор ──► :15672 панель RabbitMQ (mgmt), Swagger сервисов — через шлюз https://localhost:8443
 Prometheus (mon) ──► /metrics всех сервисов (app, data) ──► Grafana :3000
 Логи всех контейнеров ──► Logstash (mon) ──► Elasticsearch ──► Kibana :5601
```

Что даёт сегментация:
* frontend и посторонний клиент в dmz **не видят** базу, кэш и брокер: в их сети таких адресов просто нет;
* сегмент data помечен `internal: true`: из него нельзя выйти в интернет, даже если сервис взломают;
* у каждого сервиса доступ только к тем сегментам, которые ему нужны (notification — только data);
* Prometheus подключён к app и data, чтобы собирать метрики, но и там его пропускают только firewall-правила «prometheus -> ... /metrics» на нужный порт.

## 2. Межсетевой экран (firewall)

Внутри одного сегмента контейнеры по умолчанию видят друг друга. Например, cart-service и
PostgreSQL оба в data, хотя корзине база не нужна. Поэтому каждый сервис закрыт своим firewall.

**Как устроено.** Для каждого сервиса запущен контейнер `fw-<имя>` (образ `firewall/`, iptables).
Он работает в сетевом пространстве защищаемого сервиса (`network_mode: service:<имя>`),
поэтому его правила iptables действуют на весь входящий трафик этого сервиса.
Принцип **default deny**: всё, что не разрешено явно, отбрасывается (DROP).

Порядок правил в каждом firewall (цепочка INPUT):
1. `loopback` — трафик внутри контейнера (localhost, healthcheck, DNS Docker);
2. `replies to own connections` — ответы на подключения, которые сервис открыл сам;
3. разрешающие правила из `firewall/rules/<сервис>.rules`;
4. `DEFAULT DENY` — всё остальное запрещено.

## 3. Все правила системы

| Сервис (порт) | Разрешено подключаться | Файл |
|---|---|---|
| postgres-1, postgres-2 (5432) | catalog-1/2/3, order-service, auth-service, второй узел (репликация), pg-failover, pg-backup, postgres-exporter-1/2 | `postgres.rules` |
| redis (6379) | catalog-1/2/3, cart-service, redis-exporter | `redis.rules` |
| rabbitmq-1/2/3 (любой порт) | другие узлы кластера (обмен данными кластера) | `rabbitmq.rules` |
| rabbitmq-1/2/3 (5672) | order-service, notification-service | `rabbitmq.rules` |
| rabbitmq-1/2/3 (15672) | только хост администратора (веб-панель) | `rabbitmq.rules` |
| rabbitmq-1/2/3 (15692) | prometheus (метрики) | `rabbitmq.rules` |
| catalog-1/2/3 (8000) | балансировщик catalog-lb, prometheus (метрики) | `catalog.rules` |
| catalog-lb (8000) | gateway, cart-service, order-service, loadtest | `catalog-lb.rules` |
| catalog-lb (8404) | хост (статистика HAProxy), prometheus (метрики) | `catalog-lb.rules` |
| cart-service (8000) | gateway, order-service, prometheus | `cart.rules` |
| order-service (8000) | gateway, prometheus | `order.rules` |
| auth-service (8000) | gateway, prometheus | `auth.rules` |
| notification-service (8000) | только prometheus (метрики); к брокеру сервис подключается сам | `notification.rules` |
| frontend (80) | только gateway 10.20.1.10 | `frontend.rules` |

Всё, чего нет в таблице, запрещено. Например: корзина → база, каталог → брокер, gateway → копия каталога в обход балансировщика, клиент → frontend напрямую.

## 4. Демонстрация (команды для PowerShell в папке проекта)

> `fw-<сервис>` работает в сети своего сервиса, поэтому команда `docker compose exec fw-cart nc ...`
> подключается **от имени cart-service**, с его IP-адреса.

### 4.1. Сегменты
```
docker network ls
docker network inspect grocery-shop-final_data --format "{{range .Containers}}{{.Name}} {{.IPv4Address}}{{println}}{{end}}"
```

### 4.2. Все правила во всех firewall
```
foreach ($s in "postgres-1","postgres-2","redis","rabbitmq-1","rabbitmq-2","rabbitmq-3","catalog-1","catalog-2","catalog-3","catalog-lb","cart","order","notification","frontend") { docker compose exec fw-$s fw show }
```

### 4.3. Разрешённые подключения проходят
```
docker compose exec fw-catalog-1 nc -zv -w 3 postgres-1 5432  # succeeded
docker compose exec fw-cart    nc -zv -w 3 redis 6379         # succeeded
docker compose exec fw-order   nc -zv -w 3 rabbitmq-1 5672    # succeeded
docker compose exec tester     curl -sk https://gateway/products/1  # JSON товара
```

### 4.4. Запрещённые подключения не проходят
```
docker compose exec fw-cart    nc -zv -w 3 postgres-1 5432    # timed out: корзине нельзя в базу
docker compose exec fw-catalog-1 nc -zv -w 3 rabbitmq-1 5672  # timed out: каталогу нельзя в брокер
docker compose exec tester     curl -m 3 http://frontend      # timed out: frontend только через gateway
docker compose exec tester     nc -zv -w 3 postgres-1 5432    # имя не найдено: другой сегмент
docker compose exec tester     nc -zv -w 3 10.20.3.31 5432    # timed out: Docker не пускает между сегментами
```
После этого `docker compose exec fw-postgres-1 fw show`: у правила `DEFAULT DENY` вырос счётчик pkts —
это и есть отброшенные пакеты от cart-service.

### 4.5. Запрещаем нужное легитимное правило — появляются ошибки
Запрещаем копиям каталога подключаться к базе. Команда для того узла, который сейчас primary
(обычно `postgres-1`; после переключения из этапа 5 — `postgres-2`):
```
docker compose exec fw-postgres-1 fw revoke catalog
```
* `curl.exe -k https://localhost:8443/products/1` → через несколько секунд 503 `База данных недоступна`;
* на сайте «В корзину» → ошибка «Каталог не смог ответить: База данных недоступна»;
* `docker compose logs --tail 5 catalog-1` → `Нет связи с PostgreSQL ... timeout expired`.

Возвращаем правила: `docker compose exec fw-postgres-1 fw restore`, всё снова работает.

Второй пример — брокер. Поскольку RabbitMQ теперь кластер (этап 5), запрет на одном узле
сервис просто обойдёт через другой (это видно в логе: `отправлено через узел rabbitmq-2`).
Чтобы получить ошибку, запрещаем order-service доступ ко всем трём узлам:
```
foreach ($n in 1,2,3) { docker compose exec fw-rabbitmq-$n fw revoke order-service }
```
Оформить заказ: заказ сохранится, но в логах order-service будет `Не удалось отправить событие в RabbitMQ`,
и письмо не придёт. Вернуть: `foreach ($n in 1,2,3) { docker compose exec fw-rabbitmq-$n fw restore }`.

## 5. Ограничения (честно на защите)

* Firewall-контейнер привязан к сетевому пространству сервиса. Если перезапустить сам сервис (`docker compose restart postgres-1`), нужно перезапустить и его
  firewall: `docker compose restart fw-postgres-1`.
* Правила фильтруют входящий трафик (INPUT). Исходящий ограничен сегментацией: сервис физически
  не может подключиться к сегменту, в котором его нет.
* Изменения через `fw revoke` временные: после перезапуска fw-контейнера правила снова берутся из файла.
