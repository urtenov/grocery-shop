#!/bin/sh
# =====================================================================
# Проверка ACL шлюза (этап 7). Запускать из контейнеров:
#   docker compose exec tester acl-test     — обычный клиент (10.20.1.99)
#   docker compose exec attacker acl-test   — адрес из блок-листа (10.20.1.66)
# =====================================================================
G=https://gateway
req() { curl -sk -o /dev/null -w "%{http_code}" "$@"; }
echo "Клиент: $(hostname -i 2>/dev/null)"
printf "  %-50s %s\n" "GET /products/1          (каталог)" "$(req $G/products/1)"
printf "  %-50s %s\n" "GET /                    (страница магазина)" "$(req $G/)"
printf "  %-50s %s\n" "GET /auth/users          (управление пользователями)" "$(req $G/auth/users)"
printf "  %-50s %s\n" "GET /catalog-api/docs    (Swagger)" "$(req $G/catalog-api/docs)"
printf "  %-50s %s\n" "POST /products/reserve   (внутренний вызов)" "$(req -X POST $G/products/reserve)"
echo "Ожидается: tester — 200, 200, 403, 403, 403; attacker — везде 403."
