"""
ЭТАП 6. Нагрузочное тестирование каталога через HAProxy (Locust).

Виртуальные покупатели листают каталог и открывают карточки товаров.
Запросы идут на балансировщик catalog-lb, он раздаёт их трём копиям каталога.
Из заголовка X-Served-By считаем, сколько запросов обработала каждая копия.

Запуск (из папки проекта):
    docker compose run --rm loadtest
Отчёт: loadtest/report.html (открыть в браузере)
"""
import random
from collections import Counter

from locust import HttpUser, between, events, task

served_by = Counter()  # сколько ответов дала каждая копия каталога


class Shopper(HttpUser):
    wait_time = between(0.5, 2)  # пауза между действиями покупателя

    def _count(self, response):
        served_by[response.headers.get("X-Served-By", "?")] += 1

    @task(5)
    def browse_catalog(self):
        with self.client.get("/products", name="GET /products", catch_response=True) as r:
            self._count(r)

    @task(3)
    def open_product(self):
        product_id = random.randint(1, 10)
        with self.client.get(f"/products/{product_id}", name="GET /products/{id}", catch_response=True) as r:
            self._count(r)

    @task(1)
    def health(self):
        with self.client.get("/health", name="GET /health", catch_response=True) as r:
            self._count(r)


@events.quitting.add_listener
def print_distribution(environment, **kwargs):
    total = sum(served_by.values()) or 1
    print("\nРаспределение запросов по копиям каталога (заголовок X-Served-By):")
    for name, count in sorted(served_by.items()):
        print(f"  {name:10s} {count:6d} запросов  ({count * 100 / total:.1f}%)")
