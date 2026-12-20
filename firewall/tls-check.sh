#!/bin/sh
# Проверка HTTPS шлюза (этап 7): docker compose exec tester tls-check
echo | openssl s_client -connect gateway:443 -servername gateway -CAfile /certs/ca.crt 2>/dev/null > /tmp/tls.txt
echo "Протокол и шифр:  $(grep -E 'New, ' /tmp/tls.txt | head -1)"
echo "Проверка цепочки: $(grep -E 'Verify return code' /tmp/tls.txt | head -1)"
echo "Сертификат:"
openssl x509 -in /tmp/tls.txt -noout -subject -issuer -serial -startdate -enddate 2>/dev/null | sed 's/^/  /'
echo "HTTP → HTTPS:     $(curl -s -o /dev/null -w '%{http_code} -> %{redirect_url}' http://gateway/products)"
