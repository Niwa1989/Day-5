"""Проверки движка, командной строки и совместимости Python/C++. Без pip."""
from pathlib import Path
import os
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "python"))
from tinydb import TinyDB, MAGIC, RECORD

CPP = os.environ.get("TINYDB_CPP")
if CPP:
    CPP = str(Path(CPP).resolve())


class CommandChecks:
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.path = Path(self.temporary.name) / "база студентов.tdb"

    def call(self, *args, ok=True, input_text=None):
        result = subprocess.run(
            [*self.command, "--file", str(self.path), *args], input=input_text,
            encoding="utf-8", capture_output=True, timeout=30,
            env={**os.environ, "PYTHONIOENCODING": "utf-8"})
        if ok:
            self.assertEqual(result.returncode, 0, result.stderr)
        else:
            self.assertNotEqual(result.returncode, 0, result.stdout)
        return result.stdout.strip()

    def test_create_and_exact_binary_format(self):
        self.assertEqual(self.call("put", "cat", "Milo"), "OK")
        self.assertEqual(self.path.read_bytes(), MAGIC + RECORD.pack(3, 4, 0) + b"catMilo")

    def test_update_and_restart(self):
        self.call("put", "student:101", "Anna;Group=IT-31")
        before = self.path.stat().st_size
        self.call("put", "student:101", "Anna;Group=IT-32")
        self.assertGreater(self.path.stat().st_size, before)
        self.assertEqual(self.call("get", "student:101"), "Anna;Group=IT-32")
        self.assertEqual(self.call("list").count("student:101 =>"), 1)

    def test_delete_survives_restart(self):
        self.call("put", "k", "v")
        self.assertEqual(self.call("delete", "k"), "DELETED")
        self.assertEqual(self.call("get", "k"), "NOT FOUND")
        self.assertEqual(self.call("list"), "")
        self.call("put", "k", "new")
        self.assertEqual(self.call("get", "k"), "new")

    def test_missing_delete_does_not_append(self):
        self.call("check")
        before = self.path.read_bytes()
        self.assertEqual(self.call("delete", "absent"), "NOT FOUND")
        self.assertEqual(self.path.read_bytes(), before)

    def test_empty_value_is_not_missing(self):
        self.call("put", "empty", "")
        self.assertEqual(self.call("get", "empty"), "")
        self.assertEqual(self.call("get", "missing"), "NOT FOUND")
        self.assertIn("empty =>", self.call("list"))

    def test_unicode_and_multiline(self):
        value = "Анна; группа ИТ-31, первая строка\nВторая строка 🐈"
        self.call("put", "студент:101", value)
        self.assertEqual(self.call("get", "студент:101"), value)
        self.call("compact")
        self.assertEqual(self.call("get", "студент:101"), value)

    def test_100_updates_in_one_process(self):
        script = "\n".join(f'put version "value {i}"' for i in range(100))
        self.call(input_text=script + "\nexit\n")
        self.assertEqual(self.call("get", "version"), "value 99")
        before = self.path.stat().st_size
        self.call("compact")
        self.assertLess(self.path.stat().st_size, before)
        self.assertEqual(self.call("get", "version"), "value 99")

    def test_compact_preserves_live_records(self):
        self.call("put", "cat", "old")
        self.call("put", "dog", "Milo")
        self.call("put", "cat", "new")
        self.call("delete", "dog")
        before = self.path.stat().st_size
        self.call("compact")
        self.assertLess(self.path.stat().st_size, before)
        self.assertEqual(dict(TinyDB(self.path).items()), {"cat": "new"})
        self.assertEqual(self.call("check"), "OK")
        content = self.path.read_bytes()
        self.call("compact")
        self.assertEqual(self.path.read_bytes(), content)

    def test_compact_empty_database(self):
        self.call("put", "gone", "data")
        self.call("delete", "gone")
        self.call("compact")
        self.assertEqual(self.path.read_bytes(), MAGIC)

    def test_invalid_key_leaves_file_intact(self):
        self.call("put", "good", "value")
        before = self.path.read_bytes()
        self.call("put", "", "bad", ok=False)
        self.assertEqual(self.path.read_bytes(), before)

    def test_corruption_rejected_without_overwrite(self):
        cases = {
            "magic": b"WRONGDB!",
            "short magic": b"TINY",
            "header": MAGIC + b"\x01\x00",
            "key body": MAGIC + RECORD.pack(5, 0, 0) + b"a",
            "value body": MAGIC + RECORD.pack(1, 5, 0) + b"ab",
            "empty key": MAGIC + RECORD.pack(0, 0, 0),
            "large key": MAGIC + RECORD.pack(1000001, 0, 0),
            "large value": MAGIC + RECORD.pack(1, 64000001, 0),
            "flag": MAGIC + RECORD.pack(1, 0, 2) + b"k",
            "tombstone value": MAGIC + RECORD.pack(1, 1, 1) + b"kv",
            "key utf8": MAGIC + RECORD.pack(1, 0, 0) + b"\xff",
            "value utf8": MAGIC + RECORD.pack(1, 1, 0) + b"k\xff",
            "surrogate utf8": MAGIC + RECORD.pack(1, 3, 0) + b"k\xed\xa0\x80",
        }
        for label, content in cases.items():
            with self.subTest(case=label):
                self.path.write_bytes(content)
                self.call("check", ok=False)
                self.assertEqual(self.path.read_bytes(), content)

    def test_every_truncation_inside_record_is_detected(self):
        content = MAGIC + RECORD.pack(3, 4, 0) + b"catMilo"
        for length in range(9, len(content)):
            with self.subTest(length=length):
                self.path.write_bytes(content[:length])
                self.call("check", ok=False)

    def test_empty_existing_file_is_initialized(self):
        self.path.touch()
        self.assertEqual(self.call("check"), "OK")
        self.assertEqual(self.path.read_bytes(), MAGIC)


class PythonCommands(CommandChecks, unittest.TestCase):
    command = [sys.executable, str(ROOT / "python/tinydb.py")]


@unittest.skipUnless(CPP, "Для C++ задайте переменную TINYDB_CPP с путём к программе")
class CppCommands(CommandChecks, unittest.TestCase):
    command = [CPP]


class PythonEngine(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.path = Path(self.temporary.name) / "engine.tdb"
        self.db = TinyDB(self.path)

    def test_check_does_not_silently_replace_index(self):
        self.db.put("key", "old")
        other = TinyDB(self.path)
        other.put("key", "new")
        self.assertFalse(self.db.check())
        self.assertEqual(self.db.get("key"), "old")
        self.db.rebuild_index()
        self.assertTrue(self.db.check())
        self.assertEqual(self.db.get("key"), "new")

    def test_failed_scan_preserves_index(self):
        self.db.put("key", "value")
        before = self.db.index.copy()
        with self.path.open("ab") as stream:
            stream.write(b"broken")
        with self.assertRaises(ValueError):
            self.db.rebuild_index()
        self.assertEqual(self.db.index, before)
        with self.assertRaises(ValueError):
            self.db.compact()

    def test_failed_replace_preserves_original_and_cleans_temp(self):
        self.db.put("key", "one")
        self.db.put("key", "two")
        before = self.path.read_bytes()
        with patch("tinydb.os.replace", side_effect=OSError("test replacement failure")):
            with self.assertRaises(OSError):
                self.db.compact()
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])
        self.assertTrue(self.db.check())

    def test_limits_apply_before_append(self):
        before = self.path.read_bytes()
        with self.assertRaises(ValueError):
            self.db.put("k" * 1000001, "v")
        with patch("tinydb.MAX_VALUE", 3):
            with self.assertRaises(ValueError):
                self.db.put("k", "1234")
        with self.assertRaises(TypeError):
            self.db.put("k", 123)
        self.assertEqual(self.path.read_bytes(), before)

    def test_truncated_value_detected_in_open_instance(self):
        self.db.put("key", "value")
        with self.path.open("r+b") as stream:
            stream.truncate(self.path.stat().st_size - 1)
        with self.assertRaises(ValueError):
            self.db.get("key")


@unittest.skipUnless(CPP, "Для межъязыковых тестов задайте TINYDB_CPP")
class Interoperability(unittest.TestCase):
    def test_both_directions(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "общая.tdb"
            db = TinyDB(path)
            db.put("студент", "Анна\nИТ-31")
            db.put("deleted", "old")
            env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
            def cpp(*args):
                r = subprocess.run([CPP, "--file", str(path), *args],
                                   capture_output=True, encoding="utf-8", timeout=30, env=env)
                self.assertEqual(r.returncode, 0, r.stderr)
                return r.stdout.strip()
            self.assertEqual(cpp("get", "студент"), "Анна\nИТ-31")
            cpp("put", "студент", "Борис 🐈")
            cpp("delete", "deleted")
            cpp("compact")
            self.assertEqual(dict(TinyDB(path).items()), {"студент": "Борис 🐈"})
            db = TinyDB(path)
            db.put("empty", "")
            db.compact()
            self.assertEqual(cpp("get", "студент"), "Борис 🐈")
            self.assertEqual(cpp("get", "empty"), "")
            self.assertEqual(cpp("get", "deleted"), "NOT FOUND")


if __name__ == "__main__":
    unittest.main()
