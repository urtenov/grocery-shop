# Образ с сетевыми инструментами:
#  * iptables — межсетевой экран (firewall);
#  * nc и curl — проверка, проходит ли подключение.
# Используется и для firewall-контейнеров fw-*, и для тестового "клиента" tester.
FROM alpine:3.20

RUN apk add --no-cache iptables netcat-openbsd curl bind-tools openssl

COPY fw.sh /usr/local/bin/fw
COPY entrypoint.sh /entrypoint.sh
COPY waf-test.sh /usr/local/bin/waf-test
COPY acl-test.sh /usr/local/bin/acl-test
COPY tls-check.sh /usr/local/bin/tls-check
COPY rules /fw/rules
RUN sed -i "s/\r$//" /usr/local/bin/fw /usr/local/bin/waf-test /usr/local/bin/acl-test /usr/local/bin/tls-check /entrypoint.sh /fw/rules/* \
    && chmod +x /usr/local/bin/fw /usr/local/bin/waf-test /usr/local/bin/acl-test /usr/local/bin/tls-check /entrypoint.sh

CMD ["/entrypoint.sh"]
