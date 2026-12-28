import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image, ImageEnhance, ImageFilter, ImageOps

from dsl import Step, compile_pipe
from nodes import OPS, Operation, Photo
from runtime import END, Channel, execute, run_nodes


MAIN = Path(__file__).resolve().with_name("main.py")
SUM = """
a:Int = numbers([1, 2, 3])
b:Int = numbers([10, 20, 30])
total:Int = add(a, b)
show(total)
"""


class TestDSL(unittest.TestCase):
    def test_plan(self):
        steps, types = compile_pipe(SUM)
        self.assertEqual(types, {"a": int, "b": int, "total": int})
        self.assertEqual(steps[2].op, "add")
        self.assertEqual(steps[2].inputs, ("a", "b"))
        self.assertEqual(steps[2].outputs, ("total",))

    def test_static_types(self):
        scheme = SUM + 'p:Photo = load("missing")\nshow(p)'
        with patch.object(threading.Thread, "start") as start:
            with self.assertRaisesRegex(ValueError, "show.*Photo.*Int"):
                execute(compile_pipe(scheme), timeout=3)
            start.assert_not_called()

    def test_output_type(self):
        with self.assertRaisesRegex(ValueError, "Int.*Photo"):
            compile_pipe("a:Photo = numbers([1])")

    def test_connections(self):
        for scheme in (
            "show(missing)",
            "a:Int = numbers([1])\nshow(a)\nshow(a)",
            "a:Int = numbers([1])\na:Int = numbers([2])",
            "a:Int = numbers([1])",
        ):
            with self.subTest(scheme=scheme), self.assertRaises(ValueError):
                compile_pipe(scheme)

    def test_syntax_and_ports(self):
        cases = [
            ("show(a", "синтаксиса"),
            ("unknown(a)", "Неизвестный узел"),
            ("b:Int = add(a)", "входов 2"),
            ("b:Int = split(a)", "выходов 2"),
        ]
        for line, reason in cases:
            with self.subTest(line=line), self.assertRaisesRegex(ValueError, reason):
                compile_pipe("a:Int = numbers([1])\n" + line)

    def test_parameters(self):
        for op in ("blur(p, -1)", "resize(p, 2.5, 4)", 'rotate(p, "90")'):
            scheme = f'p:Photo = load("in")\nx:Photo = {op}\nsave(x, "out")'
            with self.subTest(op=op), self.assertRaises(ValueError):
                compile_pipe(scheme)


class TestRuntime(unittest.TestCase):
    def test_sum_and_reuse(self):
        result = []
        with patch.dict(OPS, {"show": Operation((int,), (), result.append)}):
            execute(compile_pipe(SUM), timeout=3)
            self.assertEqual(result, [11, 22, 33])
            result.clear()
            second = SUM.replace("[10, 20, 30]", "[-1, 2, 0]")
            execute(compile_pipe(second), timeout=3)
            self.assertEqual(result, [0, 4, 3])

    def test_split_and_end(self):
        channels = {key: Channel(key, int) for key in ("n", "even", "odd")}
        for x in [1, 2, 3, 4, END]:
            channels["n"].put(x)
        step = Step(1, "split", ("n",), ("even", "odd"), ())
        run_nodes([step], channels, timeout=3)
        for name, expected in (("even", [2, 4]), ("odd", [1, 3])):
            q = channels[name]
            self.assertEqual([q.get_nowait(), q.get_nowait()], expected)
            self.assertIs(q.get_nowait(), END)
            self.assertTrue(q.empty())

    def test_unbalanced_inputs(self):
        scheme = """
        n:Int = numbers([1, 3, 5, 7, 2, 4, 6, 8])
        even:Int, odd:Int = split(n)
        total:Int = add(even, odd)
        show(total)
        """
        result = []
        with patch.dict(OPS, {"show": Operation((int,), (), result.append)}):
            execute(compile_pipe(scheme), timeout=3)
        self.assertEqual(result, [3, 7, 11, 15])

    def test_channel_guard(self):
        channel = Channel("photo", Photo)
        with self.assertRaises(TypeError):
            channel.put(123)
        self.assertTrue(channel.empty())

    def test_threads(self):
        barrier = threading.Barrier(2, timeout=5)
        workers = []

        def meet(value):
            workers.append(threading.current_thread())
            barrier.wait()

        scheme = """
        n:Int = numbers([1, 2])
        a:Int, b:Int = split(n)
        meet(a)
        meet(b)
        """
        with patch.dict(OPS, {"meet": Operation((int,), (), meet)}):
            execute(compile_pipe(scheme), timeout=5)
        self.assertEqual(len(set(workers)), 2)
        self.assertNotIn(threading.current_thread(), workers)
        self.assertTrue(all(not t.is_alive() for t in workers))

    def test_empty_streams(self):
        scheme = "a:Int = numbers([])\nb:Int = numbers([])\nx:Int = add(a,b)\nshow(x)"
        result = []
        with patch.dict(OPS, {"show": Operation((int,), (), result.append)}):
            execute(compile_pipe(scheme), timeout=3)
        self.assertEqual(result, [])


class TestProgram(unittest.TestCase):

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def launch(self, *args, answers="", code=0):
        run = subprocess.run(
            [sys.executable, "-X", "utf8", str(MAIN), *args],
            cwd=self.root, input=answers, encoding="utf-8",
            capture_output=True, timeout=15
        )
        self.assertEqual(run.returncode, code, run.stdout + run.stderr)
        self.assertNotIn("Traceback", run.stderr)
        return run.stdout

    def write_scheme(self, text):
        (self.root / "demo.pipe").write_text(text, encoding="utf-8")

    def make_photo(self, name, red=50):
        image = Image.new("RGB", (16, 12), (red, 120, 200))
        image.putpixel((5, 3), (255, 20, 0))
        image.save(self.root / name)
        return image

    def check_image(self, path, expected):
        with Image.open(self.root / path) as actual:
            self.assertEqual(actual.size, expected.size)
            self.assertEqual(actual.convert("RGB").tobytes(), expected.tobytes())

    def test_check_only(self):
        self.write_scheme('p:Photo = load("missing")\nsave(p, "out")')
        self.assertIn("p: Photo", self.launch("--check", "demo.pipe"))
        self.assertFalse((self.root / "out").exists())

    def test_no_code_in_parameters(self):
        self.write_scheme('x:Int = numbers([open("marker", "w")])\nshow(x)')
        self.launch("--check", "demo.pipe", code=2)
        self.assertFalse((self.root / "marker").exists())

    def test_wrong_type_cli(self):
        self.write_scheme('x:Int = numbers([1])\np:Photo = blur(x, 3)\nsave(p, "out")')
        log = self.launch("demo.pipe", code=2)
        self.assertRegex(log, "Строка 2.*Int.*Photo")
        self.assertFalse((self.root / "out").exists())

    def test_join(self):
        self.assertEqual(self.launch("--demo-join").strip(), "11")

    def test_missing_end(self):
        log = self.launch("--demo-hang", "--timeout", "0.3", code=1)
        self.assertRegex(log, "add.*входе №2.*«b»")

    def test_different_lengths(self):
        self.write_scheme(SUM.replace("[10, 20, 30]", "[10]"))
        log = self.launch("demo.pipe", code=1)
        self.assertIn("Входы разной длины", log)
        self.assertIn("канал b", log)

    def test_batch(self):
        photos = {f"img{i}.png": self.make_photo(f"img{i}.png", 20*i) for i in range(7)}
        self.launch(answers=".\nout\n1\n2\n2\n0\n")
        self.assertEqual(len(list((self.root / "out").glob("*.png"))), 7)
        for name, photo in photos.items():
            blurred = photo.filter(ImageFilter.GaussianBlur(2))
            expected = ImageOps.grayscale(blurred).convert("RGB")
            self.check_image("out/" + name + ".png", expected)

    def test_filter_order(self):
        photo = self.make_photo("a.png")
        self.launch(answers="a.png\nout\n3\n2\n9\n3\n0,5\n0\n")
        bright = ImageEnhance.Brightness(photo).enhance(2)
        expected = ImageEnhance.Brightness(ImageOps.invert(bright)).enhance(0.5)
        self.check_image("out/a.png.png", expected)

    def test_undo_and_resize(self):
        photo = self.make_photo("a.png")
        self.launch(answers="a.png\nout\n2\nu\n5\n8\n6\n0\n")
        expected = photo.resize((8, 6), Image.Resampling.LANCZOS)
        self.check_image("out/a.png.png", expected)

    def test_photo_branches(self):
        photo = self.make_photo("a.png")
        self.write_scheme("""
        p:Photo = load("a.png")
        a:Photo, b:Photo = fork(p)
        x:Photo = gray(a)
        y:Photo = invert(b)
        z:Photo = blend(x, y, 0.25)
        save(z, "out")
        """)
        self.launch("demo.pipe")
        gray = ImageOps.grayscale(photo).convert("RGB")
        self.check_image("out/a.png.png", Image.blend(gray, ImageOps.invert(photo), 0.25))

    def test_bad_file(self):
        (self.root / "bad.png").write_bytes(b"not a PNG")
        log = self.launch(answers="bad.png\nout\n2\n0\n", code=1)
        self.assertIn("узел «Загрузка»", log)
        self.assertFalse((self.root / "out" / "bad.png.png").exists())


if __name__ == "__main__":
    unittest.main(verbosity=2)
