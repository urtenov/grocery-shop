"""
Auth service — пользователи, роли и права доступа (RBAC). Этап 7.

Что делает:
  * хранит пользователей и роли в PostgreSQL (таблицы users и roles);
  * проверяет логин и пароль и выдаёт токен (JWT) с ролью и списком прав;
  * администратор создаёт пользователей, меняет им роль, блокирует и удаляет.

Роли и права (таблица roles, см. db/init.sql):
  admin    — users:manage, products:write, orders:read_all
  manager  — products:write
  customer — orders:create

Другие сервисы проверяют подпись токена общим секретом JWT_SECRET
и смотрят, есть ли в нём нужное право (например, каталог требует products:write
для добавления, изменения и удаления товаров).
"""
import hashlib
import hmac
import logging
import os
import secrets
import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone

import jwt
import psycopg
from fastapi import Depends, FastAPI, HTTPException
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from psycopg.rows import dict_row
from pydantic import BaseModel, Field

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s [auth] %(message)s")
log = logging.getLogger("auth")

DATABASE_URL = os.getenv("DATABASE_URL", "postgresql://shop:shop@localhost:5432/shop")
JWT_SECRET = os.getenv("JWT_SECRET", "change-me")
TOKEN_TTL_SECONDS = int(os.getenv("TOKEN_TTL_SECONDS", "3600"))  # токен действует 1 час
ADMIN_USERNAME = os.getenv("ADMIN_USERNAME", "admin")
ADMIN_PASSWORD = os.getenv("ADMIN_PASSWORD", "admin123")
PBKDF2_ITERATIONS = 200_000


class UTF8JSONResponse(JSONResponse):
    media_type = "application/json; charset=utf-8"


def db():
    return psycopg.connect(DATABASE_URL, row_factory=dict_row, autocommit=True)


# ---------- Пароли: храним только «соль + хеш», сам пароль не сохраняется ----------

def hash_password(password: str) -> str:
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), PBKDF2_ITERATIONS).hex()
    return f"pbkdf2_sha256${PBKDF2_ITERATIONS}${salt}${digest}"


def verify_password(password: str, stored: str) -> bool:
    try:
        _, iterations, salt, digest = stored.split("$")
    except ValueError:
        return False
    check = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), int(iterations)).hex()
    return hmac.compare_digest(check, digest)  # сравнение за постоянное время


# ---------- Таблицы и первый администратор ----------

SCHEMA = """
CREATE TABLE IF NOT EXISTS roles (
    name        TEXT PRIMARY KEY,
    description TEXT NOT NULL,
    permissions TEXT[] NOT NULL
);
CREATE TABLE IF NOT EXISTS users (
    id            SERIAL PRIMARY KEY,
    username      TEXT UNIQUE NOT NULL,
    password_hash TEXT NOT NULL,
    role          TEXT NOT NULL REFERENCES roles(name),
    active        BOOLEAN NOT NULL DEFAULT TRUE,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);
INSERT INTO roles (name, description, permissions) VALUES
    ('admin',    'Администратор: управляет пользователями и товарами', ARRAY['users:manage', 'products:write', 'orders:read_all']),
    ('manager',  'Менеджер: управляет товарами',                       ARRAY['products:write']),
    ('customer', 'Покупатель: оформляет заказы',                       ARRAY['orders:create'])
ON CONFLICT (name) DO NOTHING;
"""


def init_db():
    """Ждём базу, создаём таблицы (если база создана до этапа 7) и администратора по умолчанию."""
    for attempt in range(60):
        try:
            with db() as conn:
                conn.execute(SCHEMA)
                exists = conn.execute("SELECT 1 FROM users WHERE username = %s", (ADMIN_USERNAME,)).fetchone()
                if not exists:
                    conn.execute("INSERT INTO users (username, password_hash, role) VALUES (%s, %s, 'admin')",
                                 (ADMIN_USERNAME, hash_password(ADMIN_PASSWORD)))
                    log.info("Создан администратор по умолчанию: %s", ADMIN_USERNAME)
            log.info("Подключение к PostgreSQL установлено")
            return
        except psycopg.OperationalError:
            log.info("PostgreSQL ещё не готов, ждём... (попытка %s)", attempt + 1)
            time.sleep(2)
    raise RuntimeError("Не удалось подключиться к PostgreSQL")


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    yield


import warnings as _warnings
_warnings.filterwarnings("ignore", message=".*root_path.*")  # предупреждение новых версий FastAPI — не засоряем логи

app = FastAPI(title="Auth service", description="Пользователи, роли и права (RBAC)",
              default_response_class=UTF8JSONResponse, lifespan=lifespan,
              root_path=os.getenv("ROOT_PATH", ""))


# ---------- Этап 9: метрики для Prometheus (http://<сервис>:8000/metrics) ----------
import time as _time
from fastapi import Request, Response
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Gauge, Histogram, generate_latest

SERVICE_NAME = "auth"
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
LOGINS = Counter("shop_logins_total", "Попытки входа: success / failure / blocked", ["result"])
ACCESS_DENIED = Counter("shop_access_denied_total", "Отказы в доступе из-за отсутствия права", ["permission"])


@app.exception_handler(psycopg.OperationalError)
async def database_unavailable(request, error):
    log.error("Нет связи с PostgreSQL: %s", str(error).strip().splitlines()[0] if str(error).strip() else repr(error))
    return UTF8JSONResponse(status_code=503, content={"detail": "База данных недоступна"})


# ---------- Токены и проверка прав ----------

bearer = HTTPBearer(auto_error=False)


def get_role(conn, role: str):
    return conn.execute("SELECT name, description, permissions FROM roles WHERE name = %s", (role,)).fetchone()


def create_token(user: dict, permissions: list) -> str:
    now = int(time.time())
    payload = {"sub": user["username"], "uid": user["id"], "role": user["role"],
               "permissions": permissions, "iat": now, "exp": now + TOKEN_TTL_SECONDS}
    return jwt.encode(payload, JWT_SECRET, algorithm="HS256")


def current_user(credentials: HTTPAuthorizationCredentials = Depends(bearer)) -> dict:
    if credentials is None:
        raise HTTPException(status_code=401, detail="Нужен токен: войдите через POST /auth/login",
                            headers={"WWW-Authenticate": "Bearer"})
    try:
        return jwt.decode(credentials.credentials, JWT_SECRET, algorithms=["HS256"])
    except jwt.ExpiredSignatureError:
        raise HTTPException(status_code=401, detail="Срок действия токена истёк, войдите заново")
    except jwt.InvalidTokenError:
        raise HTTPException(status_code=401, detail="Неверный токен")


def require_permission(permission: str):
    def checker(user: dict = Depends(current_user)) -> dict:
        if permission not in user.get("permissions", []):
            ACCESS_DENIED.labels(permission).inc()
            log.warning("Отказ в доступе: пользователь %s (роль %s) без права %s", user.get("sub"), user.get("role"), permission)
            raise HTTPException(status_code=403,
                                detail=f"Недостаточно прав: нужно право {permission}, у роли {user.get('role')} его нет")
        return user
    return checker


# ---------- Модели запросов ----------

class LoginRequest(BaseModel):
    username: str
    password: str


class UserCreate(BaseModel):
    username: str = Field(min_length=3, max_length=50, pattern=r"^[A-Za-z0-9_.-]+$")
    password: str = Field(min_length=6)
    role: str = "customer"


class UserUpdate(BaseModel):
    role: str | None = None
    active: bool | None = None
    password: str | None = Field(default=None, min_length=6)


def public(user: dict) -> dict:
    return {"id": user["id"], "username": user["username"], "role": user["role"],
            "active": user["active"], "created_at": user["created_at"].isoformat()}


# ---------- Эндпоинты ----------

@app.post("/auth/login", summary="Вход: логин и пароль → токен")
def login(request: LoginRequest):
    with db() as conn:
        user = conn.execute("SELECT * FROM users WHERE username = %s", (request.username,)).fetchone()
        if not user or not verify_password(request.password, user["password_hash"]):
            LOGINS.labels("failure").inc()
            log.warning("Неудачный вход: пользователь '%s'", request.username)
            raise HTTPException(status_code=401, detail="Неверный логин или пароль")
        if not user["active"]:
            LOGINS.labels("blocked").inc()
            log.warning("Попытка входа заблокированного пользователя '%s'", request.username)
            raise HTTPException(status_code=403, detail="Пользователь заблокирован")
        role = get_role(conn, user["role"])
    LOGINS.labels("success").inc()
    log.info("Вход выполнен: %s (роль %s)", user["username"], user["role"])
    return {"access_token": create_token(user, role["permissions"]), "token_type": "bearer",
            "expires_in": TOKEN_TTL_SECONDS, "role": user["role"], "permissions": role["permissions"]}


@app.get("/auth/me", summary="Кто я: данные из токена")
def me(user: dict = Depends(current_user)):
    return {"username": user["sub"], "role": user["role"], "permissions": user["permissions"],
            "expires_at": datetime.fromtimestamp(user["exp"], tz=timezone.utc).isoformat()}


@app.get("/auth/roles", summary="Роли и их права")
def list_roles(user: dict = Depends(current_user)):
    with db() as conn:
        return conn.execute("SELECT name, description, permissions FROM roles ORDER BY name").fetchall()


@app.get("/auth/users", summary="Список пользователей (право users:manage)")
def list_users(admin: dict = Depends(require_permission("users:manage"))):
    with db() as conn:
        return [public(u) for u in conn.execute("SELECT * FROM users ORDER BY id").fetchall()]


@app.post("/auth/users", status_code=201, summary="Создать пользователя (право users:manage)")
def create_user(request: UserCreate, admin: dict = Depends(require_permission("users:manage"))):
    with db() as conn:
        if not get_role(conn, request.role):
            raise HTTPException(status_code=400, detail=f"Нет такой роли: {request.role}. Есть: admin, manager, customer")
        try:
            user = conn.execute(
                "INSERT INTO users (username, password_hash, role) VALUES (%s, %s, %s) RETURNING *",
                (request.username, hash_password(request.password), request.role)).fetchone()
        except psycopg.errors.UniqueViolation:
            raise HTTPException(status_code=409, detail=f"Пользователь {request.username} уже существует")
    log.info("Администратор %s создал пользователя %s с ролью %s", admin["sub"], request.username, request.role)
    return public(user)


@app.patch("/auth/users/{user_id}", summary="Изменить роль, пароль или заблокировать (право users:manage)")
def update_user(user_id: int, request: UserUpdate, admin: dict = Depends(require_permission("users:manage"))):
    with db() as conn:
        user = conn.execute("SELECT * FROM users WHERE id = %s", (user_id,)).fetchone()
        if not user:
            raise HTTPException(status_code=404, detail=f"Пользователь {user_id} не найден")
        if request.role is not None:
            if not get_role(conn, request.role):
                raise HTTPException(status_code=400, detail=f"Нет такой роли: {request.role}")
            conn.execute("UPDATE users SET role = %s WHERE id = %s", (request.role, user_id))
        if request.active is not None:
            conn.execute("UPDATE users SET active = %s WHERE id = %s", (request.active, user_id))
        if request.password is not None:
            conn.execute("UPDATE users SET password_hash = %s WHERE id = %s", (hash_password(request.password), user_id))
        user = conn.execute("SELECT * FROM users WHERE id = %s", (user_id,)).fetchone()
    log.info("Администратор %s изменил пользователя %s: %s", admin["sub"], user["username"],
             request.model_dump(exclude_none=True, exclude={"password"}))
    return public(user)


@app.delete("/auth/users/{user_id}", summary="Удалить пользователя (право users:manage)")
def delete_user(user_id: int, admin: dict = Depends(require_permission("users:manage"))):
    if user_id == admin["uid"]:
        raise HTTPException(status_code=400, detail="Нельзя удалить самого себя")
    with db() as conn:
        user = conn.execute("DELETE FROM users WHERE id = %s RETURNING username", (user_id,)).fetchone()
    if not user:
        raise HTTPException(status_code=404, detail=f"Пользователь {user_id} не найден")
    log.info("Администратор %s удалил пользователя %s", admin["sub"], user["username"])
    return {"deleted": user["username"]}


@app.get("/health", summary="Проверка, что сервис жив")
def health():
    return {"status": "ok"}
