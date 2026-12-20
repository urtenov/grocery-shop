#!/bin/sh
# =====================================================================
# fw — межсетевой экран (firewall) для одного микросервиса.
#
# Контейнер fw-<имя> запускается в ТОМ ЖЕ сетевом пространстве, что и
# защищаемый сервис (network_mode: service:<имя>), поэтому правила iptables,
# которые он ставит, действуют на весь входящий трафик этого сервиса.
#
# Принцип: всё, что не разрешено явно, запрещено (default deny).
# Разрешённые подключения перечислены в файле /fw/rules/<профиль>.rules
#
# Команды (выполнять через docker compose exec fw-<имя> fw <команда>):
#   fw show            — показать все правила и счётчики пакетов
#   fw revoke <слово>  — удалить разрешающие правила, в описании которых есть <слово>
#   fw restore         — вернуть все правила из файла
#   fw apply           — (при старте) применить правила из файла
# =====================================================================
set -e

PROFILE="${FW_PROFILE:?переменная FW_PROFILE не задана}"
RULES="/fw/rules/${PROFILE}.rules"
INTERNAL_NET="10.20.0.0/16"   # все внутренние сегменты проекта

apply() {
    # Пока перестраиваем таблицу, временно разрешаем всё, затем очищаем цепочку INPUT
    iptables -P INPUT ACCEPT
    iptables -F INPUT

    # 1. Трафик внутри самого контейнера (localhost, healthcheck, DNS Docker)
    iptables -A INPUT -i lo -m comment --comment "loopback" -j ACCEPT
    # 2. Ответы на соединения, которые сервис открыл сам (например, ответ от БД)
    iptables -A INPUT -m conntrack --ctstate ESTABLISHED,RELATED -m comment --comment "replies to own connections" -j ACCEPT

    # 3. Разрешающие правила из файла профиля
    grep -v '^[[:space:]]*#' "$RULES" | grep -v '^[[:space:]]*$' | while read -r src port desc; do
        # порт: число, диапазон "a:b" или all (любой порт — для узлов одного кластера)
        if [ "$port" = "all" ]; then
            match=""
        else
            match="-p tcp --dport $port"
        fi
        if [ "$src" = "external" ]; then
            # подключения снаружи проекта: браузер на хосте через проброшенный порт
            iptables -A INPUT ! -s "$INTERNAL_NET" $match -m comment --comment "$desc" -j ACCEPT
        else
            iptables -A INPUT -s "$src" $match -m comment --comment "$desc" -j ACCEPT
        fi
    done

    # 4. Всё остальное — запрещено (пакет молча отбрасывается)
    iptables -A INPUT -m comment --comment "DEFAULT DENY" -j DROP
}

show() {
    echo "=== Firewall сервиса: ${PROFILE} (цепочка INPUT) ==="
    iptables -L INPUT -n -v --line-numbers
}

revoke() {
    word="${1:?укажите, какое правило удалить, например: fw revoke catalog-service}"
    # находим разрешающие правила со словом в описании и превращаем "-A" (добавить) в "-D" (удалить)
    lines=$(iptables -S INPUT | grep -- '-j ACCEPT' | grep -F -- "$word" | sed 's/^-A /-D /' || true)
    if [ -z "$lines" ]; then
        echo "Правил со словом '$word' не найдено"
        return
    fi
    echo "$lines" | while read -r line; do
        eval "iptables $line"
        echo "Удалено правило: $line"
    done
}

case "${1:-show}" in
    apply)   apply; echo "Правила применены для ${PROFILE}"; show ;;
    show)    show ;;
    revoke)  revoke "$2"; show ;;
    restore) apply; echo "Правила восстановлены из ${RULES}"; show ;;
    *)       echo "Использование: fw show | revoke <слово> | restore"; exit 1 ;;
esac
