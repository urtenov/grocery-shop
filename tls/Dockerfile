# Выпуск, замена и отзыв TLS-сертификатов (этап 7). Работает с папкой certs/ проекта.
FROM alpine:3.20
RUN apk add --no-cache openssl
COPY certs.sh /usr/local/bin/certs.sh
COPY ca.cnf /etc/shop-ca.cnf
RUN sed -i 's/\r$//' /usr/local/bin/certs.sh /etc/shop-ca.cnf && chmod +x /usr/local/bin/certs.sh
ENTRYPOINT ["certs.sh"]
CMD ["init"]
