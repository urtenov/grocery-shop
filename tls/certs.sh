#!/bin/sh
# =====================================================================
# ЭТАП 7. TLS-сертификаты шлюза (gateway).
# Учебный удостоверяющий центр (CA) выпускает сертификат сервера для HTTPS.
#
#   docker compose run --rm certs init     — создать CA и сертификат (если их ещё нет)
#   docker compose run --rm certs show     — текущий сертификат: серийный номер, сроки, имена
#   docker compose run --rm certs renew    — плановая замена: новый ключ и сертификат
#   docker compose run --rm certs revoke   — отзыв (ключ скомпрометирован): старый — в список
#                                            отозванных (CRL), выпускается новый
#   docker compose run --rm certs status   — журнал CA: V — действует, R — отозван
# После renew/revoke шлюз подхватывает новый сертификат без остановки:
#   docker compose exec gateway nginx -s reload
# =====================================================================
set -e
D=/certs
CA=$D/ca
CNF=/etc/shop-ca.cnf

log() { echo "[certs] $*"; }

init_ca() {
    [ -f "$D/ca.crt" ] && return
    log "создаю учебный удостоверяющий центр (CA)"
    mkdir -p "$CA/issued"
    : > "$CA/index.txt"
    echo 1000 > "$CA/serial"
    echo 1000 > "$CA/crlnumber"
    openssl req -x509 -newkey rsa:3072 -nodes -sha256 -days 3650 \
        -subj "/CN=Grocery Shop Local CA/O=Grocery Shop" \
        -keyout "$CA/ca.key" -out "$D/ca.crt" 2>/dev/null
}

issue() {
    log "выпускаю сертификат сервера (localhost, gateway)"
    openssl req -new -newkey rsa:2048 -nodes -subj "/CN=localhost/O=Grocery Shop" \
        -keyout "$D/server.key.new" -out "$D/server.csr" 2>/dev/null
    openssl ca -batch -config "$CNF" -extensions server_ext -notext \
        -in "$D/server.csr" -out "$D/server.crt.new" 2>/dev/null
    mv "$D/server.key.new" "$D/server.key"
    mv "$D/server.crt.new" "$D/server.crt"
    rm -f "$D/server.csr"
    chmod 644 "$D/server.crt" "$D/ca.crt"
    chmod 600 "$D/server.key"
    show
}

gen_crl() {
    openssl ca -config "$CNF" -gencrl -out "$D/crl.pem" 2>/dev/null
}

show() {
    openssl x509 -in "$D/server.crt" -noout -subject -issuer -serial -startdate -enddate -ext subjectAltName
}

case "${1:-init}" in
    init)
        init_ca
        if [ -f "$D/server.crt" ]; then log "сертификат уже есть"; show; else issue; fi
        gen_crl ;;
    show)
        show ;;
    renew)
        init_ca
        log "плановая замена сертификата"
        issue
        gen_crl
        log "готово. Примените: docker compose exec gateway nginx -s reload" ;;
    revoke)
        serial=$(openssl x509 -in "$D/server.crt" -noout -serial | cut -d= -f2)
        log "отзываю сертификат с серийным номером $serial (ключ считается скомпрометированным)"
        openssl ca -config "$CNF" -revoke "$D/server.crt" -crl_reason keyCompromise 2>/dev/null
        gen_crl
        log "список отозванных (CRL) обновлён: certs/crl.pem"
        issue
        gen_crl
        log "готово. Примените: docker compose exec gateway nginx -s reload" ;;
    status)
        echo "Статус Срок_до           Серийный  Субъект"
        cat "$CA/index.txt"
        echo
        openssl crl -in "$D/crl.pem" -noout -text 2>/dev/null | grep -E "Serial Number|Revocation Date|Reason|reason" || true ;;
    *)
        echo "Использование: certs.sh init | show | renew | revoke | status"; exit 1 ;;
esac
