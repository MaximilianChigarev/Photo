"""Выполнение уже проверенной схемы. Каждый экземпляр Node — отдельный поток."""
import logging
import threading
import time
from queue import Empty, Full, Queue

from nodes import OPS

END = object()  # служебное сообщение, общее для всех потоков


class Channel(Queue):
    def __init__(self, name, data_type):
        # После split одна ветвь чисел может накопиться до появления другой.
        # Лимит нужен на тяжёлых фотографиях. Числа берём из конечных списков.
        super().__init__(maxsize=0 if data_type is int else 3)
        self.name = name
        self.data_type = data_type

    def put(self, item, *args, **kwargs):
        # Дополнительная защита от ошибок в реализации самих функций Python.
        if item is not END and type(item) is not self.data_type:
            raise TypeError(f"Узел вернул неверный тип для канала «{self.name}»")
        super().put(item, *args, **kwargs)


class Cancelled(Exception):
    pass  # Сигнал отмены после ошибки другого потока


class Node(threading.Thread):
    def __init__(self, step, channels, stop, errors, timeout):
        name = "Загрузка" if step.op == "load" else step.op
        super().__init__(name=name, daemon=True)
        self.line = step.line
        self.function = OPS[step.op].function
        self.params = step.params
        self.inputs = [channels[key] for key in step.inputs]
        self.outputs = [channels[key] for key in step.outputs]
        self.stop = stop
        self.errors = errors
        self.timeout = timeout

    def read(self, channel, number):
        deadline = time.monotonic() + self.timeout
        while not self.stop.is_set():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(f"Нет данных на входе №{number} "
                                   f"(канал «{channel.name}», {self.timeout:g} с)")
            try:
                return channel.get(timeout=min(0.1, remaining))
            except Empty:
                pass  # снова проверим флаг stop и оставшееся время
        raise Cancelled()

    def send(self, result):
        if not self.outputs:
            return
        # END рассылаем всем. В остальных случаях каждому выходу своё значение.
        if result is END:
            result = (END,) * len(self.outputs)
        elif len(self.outputs) == 1:
            result = (result,)
        for channel, value in zip(self.outputs, result, strict=True):
            if value is None:
                continue
            while not self.stop.is_set():
                try:
                    channel.put(value, timeout=0.1)
                    break
                except Full:
                    pass
            else:
                raise Cancelled()

    def run(self):
        try:
            logging.info("Строка %s. Старт", self.line)
            if not self.inputs:
                for value in self.function(*self.params):
                    logging.info("Источник выдал %s", getattr(value, "name", value))
                    self.send(value)
            else:
                while not self.stop.is_set():
                    items = [self.read(ch, i) for i, ch in enumerate(self.inputs, 1)]
                    if all(x is END for x in items):
                        break
                    if any(x is END for x in items):
                        ended = [ch.name for ch, x in zip(self.inputs, items) if x is END]
                        raise ValueError("Входы разной длины. Раньше закончился канал "
                                         + ", ".join(ended))
                    labels = [getattr(item, "name", item) for item in items]
                    logging.info("Строка %s. Входы %s", self.line, labels)
                    self.send(self.function(*items, *self.params))
            self.send(END)
            logging.info("Строка %s. Завершение", self.line)
        except Cancelled:
            pass
        except Exception as error:
            self.errors.put(f"ОШИБКА: узел «{self.name}», строка {self.line}. {error}")
            self.stop.set()


def run_nodes(steps, channels, timeout):
    stop = threading.Event()
    errors = Queue()
    nodes = [Node(step, channels, stop, errors, timeout) for step in steps]
    try:
        for node in nodes:
            node.start()
        while not stop.is_set() and any(node.is_alive() for node in nodes):
            for node in nodes:
                node.join(timeout=0.05)
        if stop.is_set():
            raise RuntimeError(errors.get_nowait())
    finally:
        # Потоки, ожидающие очередь, проверяют stop не реже раза за 0,1 с.
        stop.set()
        for node in nodes:
            if node.is_alive():
                node.join(timeout=0.3)


def execute(plan, timeout):
    steps, types = plan
    channels = {key: Channel(key, kind) for key, kind in types.items()}
    run_nodes(steps, channels, timeout)
