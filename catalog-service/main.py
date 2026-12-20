"""
Catalog service — каталог товаров продуктового магазина.

Что делает:
  * хранит товары (название, категория, цена, остаток на складе) в PostgreSQL;
  * отдаёт список товаров, кэшируя его в Redis на 60 секунд;
  * резервирует (списывает) товары, когда оформляется заказ;
  * умеет добавлять, изменять и удалять товары (INSERT / UPDATE / DELETE).

Здесь видны два обязательных компонента задания: БАЗА ДАННЫХ и КЭШ.
"""
import json
import logging
import os
import time
from contextlib import asynccontextmanager

import psycopg
import redis
import jwt
from fastapi import Depends, FastAPI, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from fastapi.responses import JSONResponse
from psycopg.rows import dict_row
from pydantic import BaseModel, Field

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s [catalog] %(message)s")
log = logging.getLogger("catalog")

# Адреса берём из переменных окружения (их задаёт docker-compose.yml).
# "postgres" и "redis" — это имена контейнеров: внутри Docker-сети они работают как адреса.
DATABASE_URL = os.getenv("DATABASE_URL", "postgresql://shop:shop@localhost:5432/shop")
REDIS_URL = os.getenv("REDIS_URL", "redis://localhost:6379/0")

CACHE_KEY = "catalog:products"   # ключ, под которым список товаров лежит в Redis
CACHE_TTL = 60                   # сколько секунд кэш считается свежим

# Учебная задержка: имитирует "тяжёлый" запрос к БД, чтобы на демо была видна
# разница во времени ответа с кэшем и без. В реальном проекте её бы не было.
SLOW_DB_SECONDS = float(os.getenv("SLOW_DB_SECONDS", "0.5"))
# Этап 6: каталог запущен в нескольких копиях за HAProxy — у каждой своё имя
INSTANCE = os.getenv("INSTANCE_NAME", os.getenv("HOSTNAME", "catalog"))
# Этап 7: токены выдаёт auth-service, каталог проверяет их подпись общим секретом
JWT_SECRET = os.getenv("JWT_SECRET", "change-me")


class UTF8JSONResponse(JSONResponse):
    # Явно указываем кодировку, чтобы русские буквы везде отображались правильно
    media_type = "application/json; charset=utf-8"


cache = redis.Redis.from_url(REDIS_URL, decode_responses=True)

class ProductIn(BaseModel):
    name: str
    category: str
    price: float = Field(gt=0)
    stock: int = Field(ge=0)


class ReserveItem(BaseModel):
    product_id: int
    quantity: int = Field(gt=0)


class ReserveRequest(BaseModel):
    items: list[ReserveItem]


def db():
    """Открывает соединение с PostgreSQL. Строки возвращаются как словари."""
    return psycopg.connect(DATABASE_URL, row_factory=dict_row)


def init_db():
    """
    Ждём, пока PostgreSQL будет готов.
    Таблицы и стартовые товары создаёт сама база из файла db/init.sql,
    поэтому в коде сервиса схемы нет.
    """
    for attempt in range(30):  # БД может стартовать чуть позже сервиса — пробуем несколько раз
        try:
            with db() as conn:
                count = conn.execute("SELECT COUNT(*) AS c FROM products").fetchone()["c"]
            cache.delete(CACHE_KEY)
            log.info("[%s] Подключение к PostgreSQL и Redis установлено, товаров в каталоге: %s", INSTANCE, count)
            return
        except (psycopg.OperationalError, psycopg.errors.UndefinedTable):
            log.info("PostgreSQL ещё не готов, ждём... (попытка %s)", attempt + 1)
            time.sleep(2)
    raise RuntimeError("Не удалось подключиться к PostgreSQL (или нет таблицы products — проверьте db/init.sql)")


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()  # выполняется один раз при старте сервиса
    yield


import warnings as _warnings
_warnings.filterwarnings("ignore", message=".*root_path.*")  # предупреждение новых версий FastAPI — не засоряем логи

app = FastAPI(title="Catalog service", description="Каталог товаров",
              default_response_class=UTF8JSONResponse, lifespan=lifespan,
              root_path=os.getenv("ROOT_PATH", ""))  # префикс, под которым Swagger открыт через gateway

# ---------- Этап 9: метрики для Prometheus (http://<сервис>:8000/metrics) ----------
import time as _time
from fastapi import Request, Response
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Gauge, Histogram, generate_latest

SERVICE_NAME = "catalog"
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
CACHE_REQUESTS = Counter("catalog_cache_requests_total", "Запросы списка товаров: из кэша (hit) или из базы (miss)", ["result"])
PRODUCT_STOCK = Gauge("shop_product_stock", "Остаток товара на складе, шт.", ["product"])


# ---------- Этап 7: проверка прав (RBAC) ----------
bearer = HTTPBearer(auto_error=False)



def require_permission(permission: str):
    """Зависимость FastAPI: пропускает запрос, только если в токене есть нужное право."""
    def checker(credentials: HTTPAuthorizationCredentials = Depends(bearer)):
        if credentials is None:
            raise HTTPException(status_code=401, detail="Нужен токен: войдите через POST /auth/login",
                                headers={"WWW-Authenticate": "Bearer"})
        try:
            payload = jwt.decode(credentials.credentials, JWT_SECRET, algorithms=["HS256"])
        except jwt.ExpiredSignatureError:
            raise HTTPException(status_code=401, detail="Срок действия токена истёк, войдите заново")
        except jwt.InvalidTokenError:
            raise HTTPException(status_code=401, detail="Неверный токен")
        if permission not in payload.get("permissions", []):
            log.warning("Отказ в доступе: пользователь %s (роль %s) без права %s",
                        payload.get("sub"), payload.get("role"), permission)
            raise HTTPException(status_code=403,
                                detail=f"Недостаточно прав: нужно право {permission}, у роли {payload.get('role')} его нет")
        return payload
    return checker


@app.middleware("http")
async def add_instance_header(request, call_next):
    # в каждом ответе видно, какая копия каталога его обработала
    response = await call_next(request)
    response.headers["X-Instance"] = INSTANCE
    return response


@app.exception_handler(psycopg.OperationalError)
async def database_unavailable(request, error):
    # Нет связи с PostgreSQL (упал, недоступен по сети или закрыт firewall) — отвечаем понятной ошибкой 503
    log.error("Нет связи с PostgreSQL: %s", str(error).strip().splitlines()[0] if str(error).strip() else repr(error))
    return UTF8JSONResponse(status_code=503, content={"detail": "База данных недоступна"})


@app.exception_handler(redis.exceptions.RedisError)
async def cache_unavailable(request, error):
    # Нет связи с Redis — отвечаем понятной ошибкой 503
    log.error("Нет связи с Redis: %r", error)
    return UTF8JSONResponse(status_code=503, content={"detail": "Redis недоступен"})


SELECT_PRODUCTS = "SELECT id, name, category, price::float AS price, stock FROM products"


@app.get("/products", summary="Список товаров (с кэшем Redis)")
def list_products():
    started = time.perf_counter()

    # 1. Сначала смотрим в кэш
    cached = cache.get(CACHE_KEY)
    if cached:
        CACHE_REQUESTS.labels("hit").inc()
        ms = round((time.perf_counter() - started) * 1000, 1)
        log.info("GET /products -> ИЗ КЭША Redis (%s мс)", ms)
        return {"source": "cache (Redis)", "response_time_ms": ms, "items": json.loads(cached)}

    # 2. Кэш пуст — идём в базу данных
    CACHE_REQUESTS.labels("miss").inc()
    time.sleep(SLOW_DB_SECONDS)
    with db() as conn:
        items = conn.execute(SELECT_PRODUCTS + " ORDER BY id").fetchall()
    for item in items:
        PRODUCT_STOCK.labels(item["name"]).set(item["stock"])

    # 3. Кладём результат в кэш на CACHE_TTL секунд
    cache.set(CACHE_KEY, json.dumps(items, ensure_ascii=False), ex=CACHE_TTL)
    ms = round((time.perf_counter() - started) * 1000, 1)
    log.info("GET /products -> кэш пуст, ИЗ БД PostgreSQL (%s мс), сохранено в кэш на %s с", ms, CACHE_TTL)
    return {"source": "database (PostgreSQL)", "response_time_ms": ms, "items": items}


@app.get("/products/{product_id}", summary="Один товар")
def get_product(product_id: int):
    with db() as conn:
        product = conn.execute(SELECT_PRODUCTS + " WHERE id = %s", (product_id,)).fetchone()
    if product is None:
        raise HTTPException(status_code=404, detail=f"Товар {product_id} не найден")
    return product


@app.post("/products", status_code=201, summary="Добавить товар (нужно право products:write)")
def create_product(product: ProductIn, user: dict = Depends(require_permission("products:write"))):
    with db() as conn:
        created = conn.execute(
            "INSERT INTO products (name, category, price, stock) VALUES (%s, %s, %s, %s) "
            "RETURNING id, name, category, price::float AS price, stock",
            (product.name, product.category, product.price, product.stock),
        ).fetchone()
    cache.delete(CACHE_KEY)  # данные изменились — старый кэш больше не верен
    log.info("Добавлен товар %s, кэш сброшен", created["id"])
    return created


@app.put("/products/{product_id}", summary="Изменить товар (UPDATE, нужно право products:write)")
def update_product(product_id: int, product: ProductIn, user: dict = Depends(require_permission("products:write"))):
    with db() as conn:
        updated = conn.execute(
            "UPDATE products SET name = %s, category = %s, price = %s, stock = %s WHERE id = %s "
            "RETURNING id, name, category, price::float AS price, stock",
            (product.name, product.category, product.price, product.stock, product_id),
        ).fetchone()
    if updated is None:
        raise HTTPException(status_code=404, detail=f"Товар {product_id} не найден")
    cache.delete(CACHE_KEY)  # данные изменились — сбрасываем кэш
    log.info("Пользователь %s изменил товар %s, кэш сброшен", user.get("sub"), product_id)
    return updated


@app.delete("/products/{product_id}", summary="Удалить товар (DELETE, нужно право products:write)")
def delete_product(product_id: int, user: dict = Depends(require_permission("products:write"))):
    with db() as conn:
        deleted = conn.execute(
            "DELETE FROM products WHERE id = %s RETURNING id, name", (product_id,)
        ).fetchone()
    if deleted is None:
        raise HTTPException(status_code=404, detail=f"Товар {product_id} не найден")
    cache.delete(CACHE_KEY)  # товара больше нет — сбрасываем кэш
    log.info("Пользователь %s удалил товар %s '%s', кэш сброшен", user.get("sub"), deleted["id"], deleted["name"])
    return {"deleted": deleted}


@app.post("/products/reserve", summary="Зарезервировать товары под заказ (вызывает order-service)")
def reserve_products(request: ReserveRequest):
    """
    Списывает остатки сразу для всех товаров заказа.
    Всё происходит в одной транзакции: если хотя бы одного товара не хватает,
    ничего не списывается (откат транзакции).
    """
    reserved = []
    with db() as conn:  # при ошибке внутри блока транзакция откатится автоматически
        for item in request.items:
            # FOR UPDATE блокирует строку, чтобы два заказа одновременно не списали один товар
            product = conn.execute(
                "SELECT id, name, price::float AS price, stock FROM products WHERE id = %s FOR UPDATE",
                (item.product_id,),
            ).fetchone()
            if product is None:
                raise HTTPException(status_code=404, detail=f"Товар {item.product_id} не найден")
            if product["stock"] < item.quantity:
                log.info("Резерв отклонён: '%s' — нужно %s, в наличии %s",
                         product["name"], item.quantity, product["stock"])
                raise HTTPException(
                    status_code=409,
                    detail=f"Недостаточно товара '{product['name']}': нужно {item.quantity}, в наличии {product['stock']}",
                )
            conn.execute("UPDATE products SET stock = stock - %s WHERE id = %s", (item.quantity, item.product_id))
            reserved.append({"product_id": product["id"], "name": product["name"],
                             "price": product["price"], "quantity": item.quantity})
    cache.delete(CACHE_KEY)  # остатки изменились — сбрасываем кэш
    log.info("Зарезервировано позиций: %s, кэш сброшен", len(reserved))
    return {"items": reserved}


@app.get("/health", summary="Проверка, что сервис жив")
def health():
    return {"status": "ok", "instance": INSTANCE}
