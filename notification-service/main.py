"""
Notification service — уведомления покупателям.

Это не веб-сервер, а "слушатель" (consumer): он подключается к RabbitMQ,
подписывается на очередь "order.created" и обрабатывает каждое событие о новом заказе.

Настоящую почту в учебном проекте не отправляем — вместо этого печатаем
"письмо" в лог. Посмотреть его можно командой:
    docker compose logs -f notification-service
"""
import json
import logging
import os
import time

import pika
from prometheus_client import Counter, start_http_server
import warnings

warnings.filterwarnings("ignore", category=DeprecationWarning)  # pika предупреждает о будущей версии 2.0

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s [notification] %(message)s")
log = logging.getLogger("notification")
logging.getLogger("pika").setLevel(logging.WARNING)  # убираем служебный шум библиотеки pika

# Этап 5: кластер RabbitMQ из трёх узлов — адреса через запятую
RABBITMQ_URLS = [u.strip() for u in os.getenv("RABBITMQ_URLS", os.getenv("RABBITMQ_URL", "amqp://guest:guest@localhost:5672/%2F")).split(",") if u.strip()]
QUEUE_ARGS = {"x-queue-type": "quorum"}  # quorum-очередь: копии на нескольких узлах

def connect_rabbitmq():
    """Подключение к кластеру RabbitMQ: пробуем узлы по очереди, пока один не ответит.
    Если узел выключен, его имя даже не находится в DNS, поэтому перебираем сами."""
    last_error = None
    for url in RABBITMQ_URLS:
        try:
            return pika.BlockingConnection(pika.URLParameters(url))
        except Exception as error:
            last_error = error
    raise last_error

QUEUE = "order.created"


def connect():
    """Подключаемся к RabbitMQ, повторяя попытки, пока он не запустится."""
    while True:
        try:
            return connect_rabbitmq()
        except Exception as error:  # брокер ещё не запустился, недоступен по сети или таймаут
            log.info("RabbitMQ недоступен (%s), ждём...", type(error).__name__)
            time.sleep(3)


# Этап 9: метрики для Prometheus на порту 8000 (http://notification-service:8000/metrics)
NOTIFICATIONS = Counter("shop_notifications_sent_total", "Отправленные уведомления о заказах")


def on_order_created(channel, method, properties, body):
    """Вызывается автоматически на каждое новое сообщение в очереди."""
    event = json.loads(body)
    lines = "\n".join(
        f"      - {item['name']} x{item['quantity']} = {item['price'] * item['quantity']:.2f} руб."
        for item in event["items"]
    )
    log.info(
        "Получено событие %s из RabbitMQ. Отправляем письмо:\n"
        "    Кому: покупатель #%s\n"
        "    Тема: Ваш заказ #%s оформлен\n"
        "    Состав заказа:\n%s\n"
        "    Итого: %.2f руб.",
        event["event"], event["user_id"], event["order_id"], lines, event["total"],
    )
    # Подтверждаем (ack), что сообщение обработано, — только после этого RabbitMQ удалит его из очереди.
    # Если сервис упадёт до ack, сообщение не потеряется и будет доставлено повторно.
    channel.basic_ack(delivery_tag=method.delivery_tag)
    NOTIFICATIONS.inc()


def main():
    start_http_server(8000)  # страница /metrics для Prometheus
    while True:
        connection = connect()
        try:
            channel = connection.channel()
            channel.queue_declare(queue=QUEUE, durable=True, arguments=QUEUE_ARGS)
            channel.basic_qos(prefetch_count=1)  # брать по одному сообщению за раз
            channel.basic_consume(queue=QUEUE, on_message_callback=on_order_created)
            log.info("Подключились к RabbitMQ (узел %s), слушаем очередь '%s'", connection._impl.params.host, QUEUE)
            channel.start_consuming()
        except Exception as error:
            log.info("Соединение с RabbitMQ потеряно (%s), переподключаемся...", type(error).__name__)
            time.sleep(3)


if __name__ == "__main__":
    main()
