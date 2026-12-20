#!/bin/sh
# =====================================================================
# Проверка правил WAF (этап 8). Запускать из контейнера tester:
#   docker compose exec tester waf-test          — все правила по очереди
#   docker compose exec tester waf-test rate     — только лимит 10 запросов/мин
#   docker compose exec tester waf-test sqli | xss | scanner
# Ожидаемо: обычный запрос — 200, атака — 403, 11-й запрос за минуту — 429.
# =====================================================================
G=https://gateway
req() { curl -sk -o /dev/null -w "%{http_code}" "$@"; }
line() {
    hint=""
    [ "$2" = "429" ] && [ "$3" != "429" ] && hint="  <- лимит 10 запросов/мин уже исчерпан, повторите через минуту"
    printf "  %-58s %s  (ожидается %s)%s\n" "$1" "$2" "$3" "$hint"
}
next_minute() {
    s=$(date +%S); s=${s#0}
    echo "  ...жду начала следующей минуты ($((60 - s)) с), чтобы счётчик лимита обнулился"
    sleep $((61 - s))
}

rate() {
    echo "ПРАВИЛО 1. Не более 10 запросов в минуту с одного адреса ($(hostname -i 2>/dev/null))"
    s=$(date +%S); s=${s#0}; [ "$s" -gt 45 ] && next_minute
    codes=""
    i=1
    while [ $i -le 12 ]; do codes="$codes $(req $G/products)"; i=$((i + 1)); done
    echo "  12 запросов подряд:$codes"
    echo "  (ожидается: 10 раз 200, затем 429 — Слишком много запросов)"
    echo "  ответ при блокировке: $(curl -sk $G/products)"
}

sqli() {
    echo "ПРАВИЛО 2. SQL-инъекции"
    line "обычный запрос  GET /products/1" "$(req $G/products/1)" 200
    line "в параметре     GET /products?search=1' OR '1'='1" "$(req "$G/products?search=1%27%20OR%20%271%27%3D%271")" 403
    line "в JSON          POST /auth/login {username: admin' OR 1=1 --}" "$(req -X POST $G/auth/login -H 'content-type: application/json' -d '{"username":"admin'"'"' OR 1=1 --","password":"x"}')" 403
}

xss() {
    echo "ПРАВИЛО 3. XSS (внедрение JavaScript)"
    line "обычный запрос  POST /cart/1/items {product_id: 1}" "$(req -X POST $G/cart/1/items -H 'content-type: application/json' -d '{"product_id":1,"quantity":1}')" 200
    line "в JSON          {product_id: <script>alert(1)</script>}" "$(req -X POST $G/cart/1/items -H 'content-type: application/json' -d '{"product_id":"<script>alert(1)</script>","quantity":1}')" 403
    line "в параметре     GET /products?q=<img src=x onerror=alert(1)>" "$(req "$G/products?q=%3Cimg%20src%3Dx%20onerror%3Dalert(1)%3E")" 403
}

scanner() {
    echo "ПРАВИЛО 4. Сканеры уязвимостей (по User-Agent)"
    line "обычный браузер (Mozilla/5.0)" "$(req -A 'Mozilla/5.0' $G/products/1)" 200
    line "sqlmap" "$(req -A 'sqlmap/1.8.2#stable' $G/products/1)" 403
    line "Nikto" "$(req -A 'Mozilla/5.00 (Nikto/2.5.0)' $G/products/1)" 403
}

case "${1:-all}" in
    rate) rate ;;
    sqli) sqli ;;
    xss) xss ;;
    scanner) scanner ;;
    all)
        # 9 проверок ниже укладываются в лимит, если начать с новой минуты
        next_minute
        sqli; echo; xss; echo; scanner; echo
        next_minute
        rate ;;
    *) echo "Использование: waf-test [all|rate|sqli|xss|scanner]"; exit 1 ;;
esac
echo
echo "Журнал срабатываний: docker compose logs gateway | Select-String WAF"
