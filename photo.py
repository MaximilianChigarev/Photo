"""Учебный проект по СМП: конвейер обработки изображений."""

import argparse
import math
import threading
import time
from pathlib import Path
from queue import Queue, Empty, Full

from PIL import Image, ImageEnhance, ImageFilter, ImageOps

END = object()  # Маркер окончания потока данных
EXTENSIONS = {".png", ".jpg", ".jpeg", ".bmp", ".webp", ".tif", ".tiff"}


# 1. Универсальный узел конвейера
class Cancelled(Exception):
    """Другой узел уже сообщил об ошибке."""


class Node(threading.Thread):
    def __init__(self, name, function, inputs, outputs, stop, errors, timeout):
        super().__init__(name=name, daemon=True)
        self.function = function
        self.inputs = inputs
        self.outputs = outputs
        self.stop = stop
        self.errors = errors
        self.timeout = timeout

    def read(self, queue, number):
        """Получаем данные, но не ждём бесконечно."""
        deadline = time.monotonic() + self.timeout
        while not self.stop.is_set():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(f"Нет данных на входе №{number} ({self.timeout:g} с)")
            try:
                return queue.get(timeout=min(0.1, remaining))
            except Empty:
                pass
        raise Cancelled()

    def send(self, item):
        """Ограниченная очередь не позволяет накопить все фото в памяти."""
        for queue in self.outputs:
            while not self.stop.is_set():
                try:
                    queue.put(item, timeout=0.1)
                    break
                except Full:
                    pass
            else:
                raise Cancelled()

    def run(self):
        try:
            if not self.inputs:
                # Источник: функция выдаёт изображения по одному.
                for item in self.function():
                    self.send(item)
                self.send(END)
            else:
                while not self.stop.is_set():
                    items = [
                        self.read(queue, number)
                        for number, queue in enumerate(self.inputs, 1)
                    ]

                    if all(item is END for item in items):
                        self.send(END)
                        break

                    if any(item is END for item in items):
                        raise RuntimeError("Входы завершились несогласованно")

                    result = self.function(*items)
                    self.send(result)

            if not self.stop.is_set():
                print(f"[{self.name}] Завершён", flush=True)

        except Cancelled:
            pass
        except Exception as error:
            self.errors.put((self.name, str(error)))
            self.stop.set()


# 2. Загрузка и сохранение изображений
def load_images(files):
    for path in files:
        with Image.open(path) as source:
            image = ImageOps.exif_transpose(source).convert("RGB")
        print(f"[Загрузка] {path.name}", flush=True)
        yield path.name, image


def save_image(data, directory):
    name, image = data
    path = directory / (name + ".png")
    image.save(path)
    print(f"[Сохранение] {path.name}", flush=True)


# 3. Консольный выбор фильтров
def ask_number(prompt, default, minimum, maximum, integer=False):
    while True:
        raw = input(f"{prompt} [{default}]: ").strip().replace(",", ".")
        try:
            value = (int if integer else float)(raw) if raw else default
            if math.isfinite(value) and minimum <= value <= maximum:
                return value
        except ValueError:
            pass
        print(f"Введите число от {minimum} до {maximum}.")


def choose_filters():
    filters = []

    while True:
        print("\nТекущий конвейер:")
        names = [name for name, function in filters]
        print(" → ".join(["Загрузка", *names, "Сохранение"]))
        print("""
1. Размытие
2. Чёрно-белый фильтр
3. Яркость
4. Контрастность
5. Изменение размера
6. Резкость
7. Поворот
8. Насыщенность
9. Инверсия цветов

U. Удалить последний фильтр
0. Запустить конвейер
""")
        choice = input("Выберите операцию: ").strip().lower()

        if choice == "0":
            return filters
        if choice == "u":
            if filters:
                filters.pop()
            continue

        if choice == "1":
            r = ask_number("Радиус размытия", 3.0, 0, 100)
            filters.append((f"Размытие ({r:g})",
                            lambda image, r=r: image.filter(ImageFilter.GaussianBlur(r))))
        elif choice == "2":
            filters.append(("Чёрно-белый", lambda image: ImageOps.grayscale(image).convert("RGB")))
        elif choice == "3":
            k = ask_number("Яркость (1 = без изменений)", 1.5, 0, 5)
            filters.append((f"Яркость ({k:g})",
                            lambda image, k=k: ImageEnhance.Brightness(image).enhance(k)))
        elif choice == "4":
            k = ask_number("Контрастность (1 = без изменений)", 1.5, 0, 5)
            filters.append((f"Контрастность ({k:g})",
                            lambda image, k=k: ImageEnhance.Contrast(image).enhance(k)))
        elif choice == "5":
            w = ask_number("Ширина, px", 800, 1, 10000, integer=True)
            h = ask_number("Высота, px", 600, 1, 10000, integer=True)
            filters.append((f"Размер ({w}×{h})",
                            lambda image, w=w, h=h: image.resize((w, h), Image.Resampling.LANCZOS)))
        elif choice == "6":
            k = ask_number("Резкость (1 = без изменений)", 2.0, 0, 5)
            filters.append((f"Резкость ({k:g})",
                            lambda image, k=k: ImageEnhance.Sharpness(image).enhance(k)))
        elif choice == "7":
            a = ask_number("Угол против часовой стрелки, градусы", 90.0, -360, 360)
            filters.append((f"Поворот ({a:g}°)",
                            lambda image, a=a: image.rotate(a, expand=True)))
        elif choice == "8":
            k = ask_number("Насыщенность (0 = ч/б, 1 = исходная)", 1.5, 0, 5)
            filters.append((f"Насыщенность ({k:g})",
                            lambda image, k=k: ImageEnhance.Color(image).enhance(k)))
        elif choice == "9":
            filters.append(("Инверсия", ImageOps.invert))
        else:
            print("Неизвестная операция.")


def apply_filter(data, name, function):
    filename, image = data
    result = function(image)
    print(f"[{name}] {filename}", flush=True)
    return filename, result


# 4. Запуск и контроль потоков
def run_nodes(nodes, stop, errors):
    start = time.monotonic()
    for node in nodes:
        node.start()

    try:
        while any(node.is_alive() for node in nodes):
            for node in nodes:
                node.join(timeout=0.05)
            if stop.is_set():
                break
    except KeyboardInterrupt:
        stop.set()
        print("\nОстановлено пользователем.")
        return 130

    if stop.is_set():
        # Даём ожидающим потокам выйти после отмены.
        for node in nodes:
            node.join(timeout=0.2)
        while not errors.empty():
            name, message = errors.get_nowait()
            print(f"ОШИБКА: узел «{name}»: {message}")
        print("Конвейер аварийно остановлен.")
        return 1

    print(f"Готово. Время работы: {time.monotonic() - start:.3f} с")
    return 0


def run_pipeline(files, directory, filters, timeout):
    directory.mkdir(parents=True, exist_ok=True)
    stop = threading.Event()
    errors = Queue()
    # На каждый переход — отдельная потокобезопасная очередь.
    queues = [Queue(maxsize=3) for _ in range(len(filters) + 1)]
    nodes = [
        Node("Загрузка", lambda: load_images(files), [], [queues[0]],
             stop, errors, timeout)
    ]

    for i, (name, function) in enumerate(filters):
        node_name = f"{i + 1}. {name}"
        nodes.append(Node(
            node_name,
            lambda data, n=node_name, f=function: apply_filter(data, n, f),
            [queues[i]], [queues[i + 1]], stop, errors, timeout
        ))

    nodes.append(Node(
        "Сохранение", lambda data: save_image(data, directory),
        [queues[-1]], [], stop, errors, timeout
    ))
    print(f"\nЗапуск: {len(nodes)} потоков, {len(files)} изображений.\n")
    return run_nodes(nodes, stop, errors)


# 5. Демонстрация узла с двумя входами (отдельно от обработки фото)
def demo_join(timeout, hang):
    stop = threading.Event()
    errors = Queue()
    first, second = Queue(), Queue()

    # Имитируем данные от двух предшествующих узлов.
    first.put("Результат A")
    second.put("Результат B")
    first.put(END)
    if not hang:
        second.put(END)

    def join(a, b):
        print(f"[Объединение] {a} + {b}", flush=True)
        return a, b

    node = Node("Объединение", join,
                [first, second], [], stop, errors, timeout)
    return run_nodes([node], stop, errors)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--timeout", type=float, default=30)
    demo = parser.add_mutually_exclusive_group()
    demo.add_argument("--demo-hang", action="store_true")
    demo.add_argument("--demo-join", action="store_true")
    args = parser.parse_args()

    if not math.isfinite(args.timeout) or args.timeout <= 0:
        parser.error("Тайм-аут должен быть положительным конечным числом.")

    if args.demo_hang or args.demo_join:
        return demo_join(args.timeout, args.demo_hang)

    print("КОНВЕЙЕРНАЯ ОБРАБОТКА ИЗОБРАЖЕНИЙ")
    try:
        source = Path(input("Папка или файл [input]: ").strip().strip('"') or "input").expanduser()
        if source.is_file() and source.suffix.lower() in EXTENSIONS:
            files = [source]
        elif source.is_dir():
            files = sorted(p for p in source.iterdir()
                           if p.is_file() and p.suffix.lower() in EXTENSIONS)
        else:
            print("Указанный путь не существует или формат не поддерживается.")
            return 1

        if not files:
            print("В папке нет поддерживаемых изображений.")
            return 1

        directory = Path(input("Папка результатов [output]: ").strip().strip('"') or "output").expanduser()
        if any(p.parent.resolve() == directory.resolve() for p in files):
            print("Папка результатов должна отличаться от исходной.")
            return 1

        filters = choose_filters()
        return run_pipeline(files, directory, filters, args.timeout)
    except (KeyboardInterrupt, EOFError):
        print("\nОтменено.")
        return 130
    except OSError as error:
        print(f"Ошибка файловой системы: {error}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
