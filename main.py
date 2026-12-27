"""Конвейер СМП. Без аргументов открывается меню, с файлом выполняется схема."""
import argparse
import logging
import math
import sys
from pathlib import Path

from dsl import Step, compile_pipe, type_name
from nodes import OPS
from runtime import END, Channel, execute, run_nodes

MENU = [
    ("blur", "Размытие"), ("gray", "Чёрно-белый фильтр"),
    ("brightness", "Яркость"), ("contrast", "Контрастность"),
    ("resize", "Изменение размера"), ("sharpness", "Резкость"),
    ("rotate", "Поворот"), ("saturation", "Насыщенность"), ("invert", "Инверсия"),
]


def ask_number(rule):
    while True:
        raw = input(f"{rule.label} [{rule.default}]: ").strip().replace(",", ".")
        try:
            value = type(rule.default)(raw) if raw else rule.default
            if rule.accepts(value):
                return value
        except ValueError:
            pass
        print(f"Допустимый диапазон от {rule.low} до {rule.high}.")


def menu():
    """Меню просто пишет текст на том же DSL, что используется в файлах .pipe."""
    source = input("Папка или файл [input]: ").strip().strip('"') or "input"
    folder = input("Папка результатов [output]: ").strip().strip('"') or "output"
    lines = [f"p0:Photo = load({source!r})"]
    while True:
        last = len(lines) - 1
        sink = f"save(p{last}, {folder!r})"
        print("\nТекущая схема", *lines, sink, sep="\n")
        for i, (_, title) in enumerate(MENU, 1):
            print(f"{i}. {title}")
        choice = input("U — убрать последний фильтр, 0 — запустить. Выбор: ").strip().lower()
        if choice == "0":
            return "\n".join(lines + [sink])
        if choice == "u":
            if last > 0:
                lines.pop()
        elif choice in map(str, range(1, len(MENU) + 1)):
            op, title = MENU[int(choice) - 1]
            print(title)
            params = "".join(f", {ask_number(rule)!r}" for rule in OPS[op].params)
            lines.append(f"p{last + 1}:Photo = {op}(p{last}{params})")
        else:
            print("Неизвестная команда.")


def demo_join(hang, timeout):
    """Подадим на настоящий сумматор по одному числу и пропустим второй END при сбое."""
    channels = {key: Channel(key, int) for key in ("a", "b", "total")}
    channels["a"].put(1)
    channels["b"].put(10)
    channels["a"].put(END)
    if not hang:
        channels["b"].put(END)
    step = Step(1, "add", ("a", "b"), ("total",), ())
    run_nodes([step], channels, timeout)
    print(channels["total"].get_nowait())


def check_folders(steps):
    # Не даём двум ветвям одновременно записывать одни и те же файлы.
    sources = set()
    destinations = set()
    for step in steps:
        if step.op == "load":
            path = Path(step.params[0]).expanduser().resolve()
            sources.add(path.parent if path.is_file() else path)
        if step.op == "save":
            folder = Path(step.params[0]).expanduser().resolve()
            if folder in destinations:
                raise ValueError("Для разных узлов save укажите разные папки")
            destinations.add(folder)
    if sources & destinations:
        raise ValueError("Папка результатов должна отличаться от исходной")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("file", nargs="?", type=Path, help="схема .pipe")
    parser.add_argument("--check", action="store_true", help="только статическая проверка")
    parser.add_argument("--trace", action="store_true", help="показать работу потоков")
    parser.add_argument("--timeout", type=float, default=30, help="ожидание входа в секундах")
    demo = parser.add_mutually_exclusive_group()
    demo.add_argument("--demo-join", action="store_true", help="тест двух входов")
    demo.add_argument("--demo-hang", action="store_true", help="тест отсутствующего END")
    args = parser.parse_args()
    if args.trace:
        logging.basicConfig(level=logging.INFO, stream=sys.stdout,
                            format="%(relativeCreated)7.1f мс [%(threadName)s] %(message)s")
    if not math.isfinite(args.timeout) or args.timeout <= 0:
        parser.error("Тайм-аут должен быть конечным положительным числом")
    if (args.demo_join or args.demo_hang) and (args.file or args.check):
        parser.error("Демонстрации запускаются отдельно от проверки и файлов")
    if args.check and not args.file:
        parser.error("Укажите файл схемы после --check")

    try:
        if args.demo_join or args.demo_hang:
            demo_join(args.demo_hang, args.timeout)
            return 0
        text = args.file.read_text(encoding="utf-8-sig") if args.file else menu()
        plan = compile_pipe(text)
        steps, types = plan
        print("Типы проверены. Узлов", len(steps))
        if args.check:
            for key, kind in types.items():
                print(f"  {key}: {type_name(kind)}")
            return 0
        check_folders(steps)
        execute(plan, args.timeout)
        print("Конвейер завершён.")
        return 0
    except (KeyboardInterrupt, EOFError):
        print("Отменено.")
        return 130
    except ValueError as error:
        print(f"Ошибка схемы. {error}")
        return 2
    except (OSError, RuntimeError) as error:
        print(error)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
