"""
Cart service — корзина покупателя.

Корзина хранится прямо в Redis (без PostgreSQL), потому что:
  * это временные данные — брошенная корзина сама удалится через 24 часа (TTL);
  * Redis очень быстрый, а корзину дёргают постоянно.

Устройство в Redis: ключ "cart:<user_id>" — это хэш (словарь),
где поле = id товара, значение = количество. Например:
    cart:1  ->  {"3": "2", "5": "1"}   (2 шт. товара №3 и 1 шт. товара №5)
"""
import logging
import os

import httpx
import redis
from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s [cart] %(message)s")
log = logging.getLogger("cart")

REDIS_URL = os.getenv("REDIS_URL", "redis://localhost:6379/0")
CATALOG_URL = os.getenv("CATALOG_URL", "http://localhost:8001")  # адрес соседнего сервиса
CART_TTL = 24 * 60 * 60  # корзина живёт 24 часа


class UTF8JSONResponse(JSONResponse):
    media_type = "application/json; charset=utf-8"


import warnings as _warnings
_warnings.filterwarnings("ignore", message=".*root_path.*")  # предупреждение новых версий FastAPI — не засоряем логи

app = FastAPI(title="Cart service", description="Корзина покупателя", default_response_class=UTF8JSONResponse,
              root_path=os.getenv("ROOT_PATH", ""))  # префикс Swagger через gateway
store = redis.Redis.from_url(REDIS_URL, decode_responses=True)


# ---------- Этап 9: метрики для Prometheus (http://<сервис>:8000/metrics) ----------
import time as _time
from fastapi import Request, Response
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Gauge, Histogram, generate_latest

SERVICE_NAME = "cart"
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
CART_ITEMS_ADDED = Counter("shop_cart_items_added_total", "Товары, добавленные в корзины, шт.")


@app.exception_handler(redis.exceptions.RedisError)
async def cache_unavailable(request, error):
    # Нет связи с Redis — отвечаем понятной ошибкой 503
    log.error("Нет связи с Redis: %r", error)
    return UTF8JSONResponse(status_code=503, content={"detail": "Redis недоступен"})



class CartItem(BaseModel):
    product_id: int
    quantity: int = Field(gt=0, description="Сколько штук добавить")


def cart_key(user_id: int) -> str:
    return f"cart:{user_id}"


@app.get("/cart/{user_id}", summary="Содержимое корзины")
def get_cart(user_id: int):
    raw = store.hgetall(cart_key(user_id))
    items = [{"product_id": int(pid), "quantity": int(qty)} for pid, qty in raw.items()]
    return {"user_id": user_id, "items": items, "expires_in_seconds": store.ttl(cart_key(user_id))}


@app.post("/cart/{user_id}/items", summary="Добавить товар в корзину")
def add_item(user_id: int, item: CartItem):
    # Синхронный вызов другого микросервиса по HTTP: проверяем, что такой товар существует
    try:
        response = httpx.get(f"{CATALOG_URL}/products/{item.product_id}", timeout=5)
    except httpx.HTTPError:
        raise HTTPException(status_code=503, detail="Каталог недоступен, попробуйте позже")
    if response.status_code == 404:
        raise HTTPException(status_code=404, detail=f"Товар {item.product_id} не найден в каталоге")
    if response.status_code != 200:
        # каталог ответил ошибкой (например, у него нет связи с базой) — передаём причину дальше
        detail = response.json().get("detail", response.status_code)
        raise HTTPException(status_code=503, detail=f"Каталог не смог ответить: {detail}")
    product = response.json()

    key = cart_key(user_id)
    store.hincrby(key, str(item.product_id), item.quantity)  # увеличиваем количество
    store.expire(key, CART_TTL)                               # продлеваем жизнь корзины
    CART_ITEMS_ADDED.inc(item.quantity)
    log.info("Пользователь %s добавил '%s' x%s", user_id, product["name"], item.quantity)
    return get_cart(user_id)


@app.delete("/cart/{user_id}/items/{product_id}", summary="Убрать товар из корзины")
def remove_item(user_id: int, product_id: int):
    store.hdel(cart_key(user_id), str(product_id))
    return get_cart(user_id)


@app.delete("/cart/{user_id}", summary="Очистить корзину (вызывает order-service после заказа)")
def clear_cart(user_id: int):
    store.delete(cart_key(user_id))
    log.info("Корзина пользователя %s очищена", user_id)
    return {"user_id": user_id, "items": []}


@app.get("/health", summary="Проверка, что сервис жив")
def health():
    return {"status": "ok"}
