"""Статическая проверка схемы .pipe. На этом этапе узлы не выполняются."""
import ast
import keyword
from dataclasses import dataclass

from nodes import OPS, Photo


TYPES = {"Int": int, "Photo": Photo}


def type_name(kind):
    return next(name for name, value in TYPES.items() if value is kind)


@dataclass(frozen=True)
class Step:
    line: int
    op: str
    inputs: tuple[str, ...]
    outputs: tuple[str, ...]
    params: tuple


def check_parameter(rule, value):
    if rule is str:
        if type(value) is not str or not value.strip():
            raise ValueError("Путь должен быть непустой строкой")
    elif rule is list:
        if type(value) is not list or any(type(x) is not int for x in value):
            raise ValueError("numbers ожидает список целых чисел")
    elif not rule.accepts(value):
        kind = "целое число" if type(rule.default) is int else "число"
        raise ValueError(f"{rule.label} — требуется {kind} в диапазоне [{rule.low}, {rule.high}]")


def check_line(line, number, types, used):
    # Слева объявлены выходы. У приёмников (show, save) левой части нет.
    outputs = []
    if "=" in line.partition("(")[0]:
        left, line = line.split("=", 1)
        outputs = left.split(",")

    # ast разбирает только форму вызова. Код пользователя не исполняется.
    call = ast.parse(line.strip(), mode="eval").body
    if not isinstance(call, ast.Call) or not isinstance(call.func, ast.Name) or call.keywords:
        raise ValueError("Ожидается вызов узла с позиционными аргументами")
    name = call.func.id
    if name not in OPS:
        raise ValueError(f"Неизвестный узел «{name}»")
    spec = OPS[name]
    n = len(spec.inputs)
    if len(call.args) != n + len(spec.params) or len(outputs) != len(spec.outputs):
        raise ValueError(f"{name} ожидает входов {n}, параметров {len(spec.params)}, "
                         f"выходов {len(spec.outputs)}")

    # Сверяем тип каждого входа с типом ранее объявленного канала.
    inputs = []
    for i, expected in enumerate(spec.inputs):
        arg = call.args[i]
        if not isinstance(arg, ast.Name) or arg.id not in types:
            raise ValueError(f"{name}, вход №{i + 1} — нужен ранее объявленный канал")
        channel = arg.id
        if types[channel] is not expected:
            raise ValueError(f"{name}, вход №{i + 1} — канал «{channel}» имеет тип "
                             f"{type_name(types[channel])}, ожидается {type_name(expected)}")
        if channel in used:
            raise ValueError(f"Канал «{channel}» уже подключён к потребителю")
        used.add(channel)
        inputs.append(channel)

    params = []
    for rule, arg in zip(spec.params, call.args[n:]):
        try:
            value = ast.literal_eval(arg)
        except (TypeError, ValueError):
            raise ValueError(f"Параметр узла {name} должен быть константой") from None
        check_parameter(rule, value)
        params.append(value)

    # Нельзя присвоить выходу тип, отличный от заданного в каталоге узлов.
    names = []
    for decl, expected in zip(outputs, spec.outputs):
        channel, _, label = decl.partition(":")
        channel, label = channel.strip(), label.strip()
        if not channel.isidentifier() or keyword.iskeyword(channel) or not channel.isascii():
            raise ValueError(f"Недопустимое имя канала «{channel}»")
        if channel in types:
            raise ValueError(f"Канал «{channel}» объявлен повторно")
        if label not in TYPES:
            raise ValueError(f"Укажите тип канала «{channel}» — Int или Photo")
        if TYPES[label] is not expected:
            raise ValueError(f"{name} выдаёт {type_name(expected)}, канал «{channel}» объявлен как {label}")
        types[channel] = expected
        names.append(channel)
    return Step(number, name, tuple(inputs), tuple(names), tuple(params))


def compile_pipe(text):
    """Один проход по схеме. Входы всегда ссылаются на предыдущие строки."""
    types = {}       # имя канала -> статический тип
    used = set()     # каналы, для которых уже есть потребитель
    steps = []
    for number, line in enumerate(text.splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        try:
            steps.append(check_line(line, number, types, used))
        except (SyntaxError, ValueError, RecursionError) as error:
            reason = error if isinstance(error, ValueError) else "Ошибка синтаксиса вызова"
            raise ValueError(f"Строка {number}. {reason}") from None
    if not steps:
        raise ValueError("Пустая схема")
    unused = sorted(types.keys() - used)
    if unused:
        raise ValueError("Нет потребителя для каналов " + ", ".join(unused))
    return steps, types
