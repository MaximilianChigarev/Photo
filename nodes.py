"""Каталог переиспользуемых узлов. Здесь нет кода потоков и разбора DSL."""
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from PIL import Image, ImageEnhance, ImageFilter, ImageOps


@dataclass(frozen=True)
class Photo:
    name: str
    image: Image.Image


@dataclass(frozen=True)
class Operation:
    inputs: tuple[type, ...]    # тип каждого входного канала, по порядку
    outputs: tuple[type, ...]   # тип каждого выходного канала
    function: Callable
    params: tuple = ()         # константы задаются после имён входов


@dataclass(frozen=True)
class Number:
    """Один и тот же диапазон используется в меню и при проверке DSL."""
    label: str
    default: float
    low: float
    high: float

    def accepts(self, value):
        kinds = (int,) if type(self.default) is int else (int, float)
        return type(value) in kinds and self.low <= value <= self.high


def load(path):
    source = Path(path).expanduser()
    extensions = {".png", ".jpg", ".jpeg", ".bmp", ".webp", ".tif", ".tiff"}
    files = sorted(source.iterdir()) if source.is_dir() else [source]
    photos = [p for p in files if p.is_file() and p.suffix.lower() in extensions]
    if not photos:
        raise ValueError(f"Нет доступных фотографий по пути {path}")
    for file in photos:
        with Image.open(file) as image:
            yield Photo(file.name, ImageOps.exif_transpose(image).convert("RGB"))


def save(photo, directory):
    folder = Path(directory).expanduser()
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / (photo.name + ".png")
    photo.image.save(target)
    print(f"Сохранено {target}", flush=True)


def photo_filter(function, *parameters):
    """Обёртка сохраняет имя файла при применении фильтра Pillow."""
    def apply(photo, *values):
        return Photo(photo.name, function(photo.image, *values))

    return Operation((Photo,), (Photo,), apply, parameters)


def blend(a, b, alpha):
    if a.name != b.name or a.image.size != b.image.size:
        raise ValueError("Для смешивания должны совпадать имена и размеры фотографий")
    return Photo(a.name, Image.blend(a.image, b.image, alpha))


def split(x):
    # None означает, что в этот выход в текущем такте ничего не отправляем.
    return (x, None) if x % 2 == 0 else (None, x)


# Входы и выходы определены до чтения схемы. Строки реестра можно переиспользовать.
FACTOR = Number("Коэффициент (1 = без изменений)", 1.5, 0, 5)
OPS = {
    "numbers": Operation((), (int,), iter, (list,)),
    "add": Operation((int, int), (int,), lambda a, b: a + b),
    "split": Operation((int,), (int, int), split),
    "show": Operation((int,), (), lambda x: print(x, flush=True)),

    "load": Operation((), (Photo,), load, (str,)),
    "save": Operation((Photo,), (), save, (str,)),
    "fork": Operation((Photo,), (Photo, Photo), lambda p: (p, p)),
    "blend": Operation((Photo, Photo), (Photo,), blend, (Number("Доля второй ветви", 0.5, 0, 1),)),

    "blur": photo_filter(lambda im, r: im.filter(ImageFilter.GaussianBlur(r)),
                         Number("Радиус размытия", 3.0, 0, 100)),
    "gray": photo_filter(lambda im: ImageOps.grayscale(im).convert("RGB")),
    "brightness": photo_filter(lambda im, k: ImageEnhance.Brightness(im).enhance(k), FACTOR),
    "contrast": photo_filter(lambda im, k: ImageEnhance.Contrast(im).enhance(k), FACTOR),
    "resize": photo_filter(lambda im, w, h: im.resize((w, h), Image.Resampling.LANCZOS),
                           Number("Ширина, px", 800, 1, 10000), Number("Высота, px", 600, 1, 10000)),
    "sharpness": photo_filter(lambda im, k: ImageEnhance.Sharpness(im).enhance(k),
                              Number("Коэффициент резкости", 2.0, 0, 5)),
    "rotate": photo_filter(lambda im, a: im.rotate(a, expand=True),
                           Number("Угол против часовой стрелки, градусы", 90.0, -360, 360)),
    "saturation": photo_filter(lambda im, k: ImageEnhance.Color(im).enhance(k), FACTOR),
    "invert": photo_filter(ImageOps.invert),
}
