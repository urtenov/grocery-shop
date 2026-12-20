-- =====================================================================
-- Схема базы данных продуктового магазина (PostgreSQL)
--
-- Файл выполняется АВТОМАТИЧЕСКИ при первом запуске контейнера postgres:
-- docker-compose.yml монтирует его в /docker-entrypoint-initdb.d/.
-- Важно: PostgreSQL выполняет такие файлы, только когда база пустая.
-- Чтобы применить схему заново:  docker compose down -v  ->  docker compose up
-- =====================================================================

-- ---------- Каталог (catalog-service) ----------
CREATE TABLE IF NOT EXISTS products (
    id       SERIAL PRIMARY KEY,
    name     TEXT           NOT NULL,
    category TEXT           NOT NULL,
    price    NUMERIC(10, 2) NOT NULL CHECK (price > 0),
    stock    INTEGER        NOT NULL CHECK (stock >= 0)   -- остаток не может уйти в минус
);

-- ---------- Заказы (order-service) ----------
CREATE TABLE IF NOT EXISTS orders (
    id         SERIAL PRIMARY KEY,
    user_id    INTEGER        NOT NULL,
    total      NUMERIC(10, 2) NOT NULL,
    status     TEXT           NOT NULL,
    created_at TIMESTAMPTZ    NOT NULL DEFAULT now()
);

-- Позиции заказа. Название и цена копируются на момент покупки:
-- если товар потом подорожает или его удалят, старый заказ не изменится.
CREATE TABLE IF NOT EXISTS order_items (
    id         SERIAL PRIMARY KEY,
    order_id   INTEGER        NOT NULL REFERENCES orders(id) ON DELETE CASCADE,
    product_id INTEGER        NOT NULL,
    name       TEXT           NOT NULL,
    price      NUMERIC(10, 2) NOT NULL,
    quantity   INTEGER        NOT NULL CHECK (quantity > 0)
);

CREATE INDEX IF NOT EXISTS idx_orders_user_id ON orders(user_id);
CREATE INDEX IF NOT EXISTS idx_order_items_order_id ON order_items(order_id);

-- ---------- Стартовые товары ----------
INSERT INTO products (name, category, price, stock) VALUES
    ('Молоко 3,2%, 1 л',       'Молочные продукты',  89.90, 20),
    ('Кефир 1%, 900 мл',       'Молочные продукты',  79.50, 15),
    ('Сыр российский, 200 г',  'Молочные продукты', 189.00, 10),
    ('Хлеб бородинский',       'Хлеб',               55.00, 15),
    ('Батон нарезной',         'Хлеб',               49.90, 25),
    ('Яблоки, 1 кг',           'Фрукты и овощи',    129.00, 40),
    ('Бананы, 1 кг',           'Фрукты и овощи',    119.00, 30),
    ('Картофель, 1 кг',        'Фрукты и овощи',     45.00, 50),
    ('Яйца С1, 10 шт',         'Яйца',              109.00, 12),
    ('Гречка, 900 г',          'Крупы',              99.00,  3);

-- ---------- Пользователи и роли (этап 7, auth-service) ----------
-- Права роли — список строк. Сервисы проверяют нужное право в токене пользователя.
CREATE TABLE IF NOT EXISTS roles (
    name        TEXT PRIMARY KEY,
    description TEXT NOT NULL,
    permissions TEXT[] NOT NULL
);

CREATE TABLE IF NOT EXISTS users (
    id            SERIAL PRIMARY KEY,
    username      TEXT UNIQUE NOT NULL,
    password_hash TEXT NOT NULL,                 -- «соль + хеш» PBKDF2, сам пароль не хранится
    role          TEXT NOT NULL REFERENCES roles(name),
    active        BOOLEAN NOT NULL DEFAULT TRUE, -- заблокированный пользователь не может войти
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);

INSERT INTO roles (name, description, permissions) VALUES
    ('admin',    'Администратор: управляет пользователями и товарами', ARRAY['users:manage', 'products:write', 'orders:read_all']),
    ('manager',  'Менеджер: управляет товарами',                       ARRAY['products:write']),
    ('customer', 'Покупатель: оформляет заказы',                       ARRAY['orders:create'])
ON CONFLICT (name) DO NOTHING;
-- Администратора (логин и пароль из docker-compose.yml) создаёт auth-service при первом запуске.
