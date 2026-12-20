"""
Order service — оформление заказов.

Как проходит оформление заказа (POST /orders):
  1. Берём корзину пользователя у cart-service            (синхронно, HTTP)
  2. Просим catalog-service списать товары со склада      (синхронно, HTTP)
     - если чего-то не хватает, заказ не создаётся (ошибка 409)
  3. Сохраняем заказ в PostgreSQL
  4. Публикуем событие "order.created" в RabbitMQ          (АСИНХРОННО)
     - order-service не ждёт, пока письмо отправится, а сразу отвечает клиенту;
       событие заберёт notification-service, когда будет готов
  5. Очищаем корзину

Здесь виден третий обязательный компонент задания: БРОКЕР СООБЩЕНИЙ.
"""
import json
import logging
import os
import time
from contextlib import asynccontextmanager

import httpx
import pika
import warnings

warnings.filterwarnings("ignore", category=DeprecationWarning)  # pika предупреждает о будущей версии 2.0
import psycopg
from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse
from psycopg.rows import dict_row
from pydantic import BaseModel

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s [order] %(message)s")
log = logging.getLogger("order")
logging.getLogger("pika").setLevel(logging.WARNING)  # убираем служебный шум библиотеки pika

DATABASE_URL = os.getenv("DATABASE_URL", "postgresql://shop:shop@localhost:5432/shop")
# Этап 5: кластер RabbitMQ из трёх узлов — адреса через запятую, клиент подключается к первому живому
RABBITMQ_URLS = [u.strip() for u in os.getenv("RABBITMQ_URLS", os.getenv("RABBITMQ_URL", "amqp://guest:guest@localhost:5672/%2F")).split(",") if u.strip()]
# quorum-очередь хранится на нескольких узлах и переживает падение одного из них
QUEUE_ARGS = {"x-queue-type": "quorum"}

def connect_rabbitmq():
    """Подключение к кластеру RabbitMQ: пробуем узлы по очереди, пока один не ответит.
    Если узел выключен, его имя даже не находится в DNS, поэтому перебираем сами."""
    last_error = None
    for url in RABBITMQ_URLS:
        try:
            return pika.BlockingConnection(pika.URLParameters(url))
        except Exception as error:
            last_error = error
    raise last_error

CATALOG_URL = os.getenv("CATALOG_URL", "http://localhost:8001")
CART_URL = os.getenv("CART_URL", "http://localhost:8002")
QUEUE = "order.created"  # имя очереди в RabbitMQ


class UTF8JSONResponse(JSONResponse):
    media_type = "application/json; charset=utf-8"


class OrderRequest(BaseModel):
    user_id: int


def db():
    return psycopg.connect(DATABASE_URL, row_factory=dict_row)


def init_db():
    """Ждём, пока PostgreSQL будет готов. Таблицы orders и order_items создаются из db/init.sql."""
    for attempt in range(30):
        try:
            with db() as conn:
                conn.execute("SELECT 1 FROM orders LIMIT 1")
            log.info("Подключение к PostgreSQL установлено")
            return
        except (psycopg.OperationalError, psycopg.errors.UndefinedTable):
            log.info("PostgreSQL ещё не готов, ждём... (попытка %s)", attempt + 1)
            time.sleep(2)
    raise RuntimeError("Не удалось подключиться к PostgreSQL (или нет таблицы orders — проверьте db/init.sql)")


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    yield


import warnings as _warnings
_warnings.filterwarnings("ignore", message=".*root_path.*")  # предупреждение новых версий FastAPI — не засоряем логи

app = FastAPI(title="Order service", description="Оформление заказов",
              default_response_class=UTF8JSONResponse, lifespan=lifespan,
              root_path=os.getenv("ROOT_PATH", ""))  # префикс Swagger через gateway


# ---------- Этап 9: метрики для Prometheus (http://<сервис>:8000/metrics) ----------
import time as _time
from fastapi import Request, Response
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Gauge, Histogram, generate_latest

SERVICE_NAME = "order"
HTTP_REQUESTS = Counter("http_requests_total", "HTTP-запросы к сервису", ["service", "method", "path", "status"])
HTTP_LATENCY = Histogram("http_request_duration_seconds", "Время обработки HTTP-запроса, секунды",
                         ["service", "method", "path"],
                         buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5))


@app.middleware("http")
async def prometheus_middleware(request: Request, call_next):
    if request.url.path in ("/metrics", "/health"):   # служебные запросы Prometheus и HAProxy не считаем
        return await call_next(request)
    started = _time.perf_counter()
    response = await call_next(request)
    route = request.scope.get("route")
    path = route.path if route else "unknown"   # шаблон пути (/products/{product_id}), а не каждый id отдельно
    HTTP_REQUESTS.labels(SERVICE_NAME, request.method, path, str(response.status_code)).inc()
    HTTP_LATENCY.labels(SERVICE_NAME, request.method, path).observe(_time.perf_counter() - started)
    return response


@app.get("/metrics", include_in_schema=False)
def metrics():
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)
ORDERS = Counter("shop_orders_total", "Заказы: created — оформлен, rejected — не хватило товара", ["status"])
REVENUE = Counter("shop_order_amount_rub_total", "Сумма оформленных заказов, руб.")
EVENTS = Counter("shop_events_published_total", "События order.created в RabbitMQ: ok / error", ["result"])


@app.exception_handler(psycopg.OperationalError)
async def database_unavailable(request, error):
    # Нет связи с PostgreSQL (упал, недоступен по сети или закрыт firewall) — отвечаем понятной ошибкой 503
    log.error("Нет связи с PostgreSQL: %s", str(error).strip().splitlines()[0] if str(error).strip() else repr(error))
    return UTF8JSONResponse(status_code=503, content={"detail": "База данных недоступна"})



def publish_event(event: dict):
    """Отправляет событие в очередь RabbitMQ."""
    connection = connect_rabbitmq()
    try:
        channel = connection.channel()
        channel.confirm_delivery()  # брокер подтверждает, что сообщение сохранено на большинстве узлов
        # durable=True — очередь переживёт перезапуск; quorum — копии на нескольких узлах кластера
        channel.queue_declare(queue=QUEUE, durable=True, arguments=QUEUE_ARGS)
        channel.basic_publish(
            exchange="",          # стандартный обменник: доставляет сообщение в очередь с именем routing_key
            routing_key=QUEUE,
            body=json.dumps(event, ensure_ascii=False).encode("utf-8"),
            properties=pika.BasicProperties(
                content_type="application/json",
                delivery_mode=2,  # сообщение сохраняется на диск и не потеряется при перезапуске
            ),
        )
        log.info("Событие отправлено через узел RabbitMQ %s", connection._impl.params.host)
    finally:
        connection.close()


@app.post("/orders", status_code=201, summary="Оформить заказ из корзины")
def create_order(request: OrderRequest):
    user_id = request.user_id

    # 1. Корзина
    try:
        cart_response = httpx.get(f"{CART_URL}/cart/{user_id}", timeout=5)
    except httpx.HTTPError:
        raise HTTPException(status_code=503, detail="Сервис корзины недоступен")
    if cart_response.status_code != 200:
        raise HTTPException(status_code=503, detail=f"Корзина не смогла ответить: {cart_response.json().get('detail')}")
    cart = cart_response.json()
    if not cart["items"]:
        raise HTTPException(status_code=400, detail="Корзина пуста — нечего заказывать")

    # 2. Резерв товаров на складе
    try:
        response = httpx.post(f"{CATALOG_URL}/products/reserve", json={"items": cart["items"]}, timeout=5)
    except httpx.HTTPError:
        raise HTTPException(status_code=503, detail="Каталог недоступен")
    if response.status_code in (404, 409):
        ORDERS.labels("rejected").inc()
        log.info("Заказ пользователя %s отклонён: %s", user_id, response.json()["detail"])
        raise HTTPException(status_code=response.status_code, detail=response.json()["detail"])
    if response.status_code != 200:
        raise HTTPException(status_code=503, detail=f"Каталог не смог ответить: {response.json().get('detail')}")
    items = response.json()["items"]
    total = round(sum(item["price"] * item["quantity"] for item in items), 2)

    # 3. Сохраняем заказ в БД
    with db() as conn:
        order = conn.execute(
            "INSERT INTO orders (user_id, total, status) VALUES (%s, %s, 'created') "
            "RETURNING id, user_id, total::float AS total, status, created_at",
            (user_id, total),
        ).fetchone()
        for item in items:
            conn.execute(
                "INSERT INTO order_items (order_id, product_id, name, price, quantity) VALUES (%s, %s, %s, %s, %s)",
                (order["id"], item["product_id"], item["name"], item["price"], item["quantity"]),
            )
    order["created_at"] = order["created_at"].isoformat()
    order["items"] = items
    log.info("Создан заказ #%s пользователя %s на сумму %.2f руб.", order["id"], user_id, total)
    ORDERS.labels("created").inc()
    REVENUE.inc(total)

    # 4. Асинхронное событие в брокер
    try:
        publish_event({"event": "order.created", "order_id": order["id"], "user_id": user_id,
                       "total": total, "items": items})
        log.info("Событие order.created для заказа #%s отправлено в RabbitMQ", order["id"])
        EVENTS.labels("ok").inc()
    except Exception as error:  # любые ошибки связи с брокером (недоступен, таймаут, закрыт firewall)
        EVENTS.labels("error").inc()
        # Заказ уже сохранён, поэтому не роняем запрос — только пишем ошибку в лог
        log.error("Не удалось отправить событие в RabbitMQ: %r", error)

    # 5. Очищаем корзину
    try:
        httpx.delete(f"{CART_URL}/cart/{user_id}", timeout=5)
    except httpx.HTTPError:
        log.error("Не удалось очистить корзину пользователя %s", user_id)

    return order


@app.get("/orders", summary="Заказы пользователя")
def list_orders(user_id: int):
    with db() as conn:
        orders = conn.execute(
            "SELECT id, user_id, total::float AS total, status, created_at FROM orders "
            "WHERE user_id = %s ORDER BY id DESC",
            (user_id,),
        ).fetchall()
    for order in orders:
        order["created_at"] = order["created_at"].isoformat()
    return orders


@app.get("/orders/{order_id}", summary="Один заказ с позициями")
def get_order(order_id: int):
    with db() as conn:
        order = conn.execute(
            "SELECT id, user_id, total::float AS total, status, created_at FROM orders WHERE id = %s",
            (order_id,),
        ).fetchone()
        if order is None:
            raise HTTPException(status_code=404, detail=f"Заказ {order_id} не найден")
        order["items"] = conn.execute(
            "SELECT product_id, name, price::float AS price, quantity FROM order_items WHERE order_id = %s",
            (order_id,),
        ).fetchall()
    order["created_at"] = order["created_at"].isoformat()
    return order


@app.get("/health", summary="Проверка, что сервис жив")
def health():
    return {"status": "ok"}
