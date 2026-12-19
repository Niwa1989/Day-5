"""Учебный файловый движок key-value. Используется стандартная библиотека."""
from pathlib import Path
import os
import struct
import tempfile

MAGIC = b"TINYDB01"
RECORD = struct.Struct("<IIB")
MAX_KEY = 1_000_000
MAX_VALUE = 64_000_000


class TinyDB:
    def __init__(self, filename):
        self.path = Path(filename)
        if not self.path.exists() or self.path.stat().st_size == 0:
            with self.path.open("wb") as stream:
                stream.write(MAGIC)
                stream.flush()
                os.fsync(stream.fileno())
        self.index = self._scan()

    def _scan(self):
        """Строит новый индекс. При ошибке прежний индекс остаётся неизменным."""
        index = {}
        with self.path.open("rb") as stream:
            end = os.fstat(stream.fileno()).st_size
            if stream.read(len(MAGIC)) != MAGIC:
                raise ValueError("Invalid TinyDB header")
            while stream.tell() < end:
                position = stream.tell()
                raw = stream.read(RECORD.size)
                if len(raw) != RECORD.size:
                    raise ValueError(f"Truncated record header at {position}")
                key_size, value_size, deleted = RECORD.unpack(raw)
                if not 0 < key_size <= MAX_KEY or value_size > MAX_VALUE:
                    raise ValueError(f"Invalid record length at {position}")
                if deleted not in (0, 1) or (deleted == 1 and value_size != 0):
                    raise ValueError(f"Invalid deletion flag or tombstone at {position}")
                if key_size + value_size > end - stream.tell():
                    raise ValueError(f"Truncated record body at {position}")
                key = stream.read(key_size).decode("utf-8")
                offset = stream.tell()
                # Проверяем кодировку значения, но не сохраняем значение в индексе.
                stream.read(value_size).decode("utf-8")
                if deleted:
                    index.pop(key, None)
                else:
                    index[key] = (offset, value_size)
        return index

    @staticmethod
    def _encode_key(key):
        if not isinstance(key, str) or not key:
            raise ValueError("Key must be a non-empty string")
        raw = key.encode("utf-8")
        if len(raw) > MAX_KEY:
            raise ValueError("Key is too large")
        return raw

    def _append(self, key, value, deleted):
        key_bytes = self._encode_key(key)
        if not isinstance(value, str):
            raise TypeError("Value must be a string")
        value_bytes = value.encode("utf-8")
        if len(value_bytes) > MAX_VALUE:
            raise ValueError("Value is too large")
        with self.path.open("ab") as stream:
            stream.write(RECORD.pack(len(key_bytes), len(value_bytes), deleted))
            stream.write(key_bytes)
            offset = stream.tell()
            stream.write(value_bytes)
            stream.flush()
            os.fsync(stream.fileno())
        # Индекс меняется только после успешного завершения записи.
        if deleted:
            self.index.pop(key, None)
        else:
            self.index[key] = (offset, len(value_bytes))

    def put(self, key, value):
        self._append(key, value, 0)

    def get(self, key):
        self._encode_key(key)
        location = self.index.get(key)
        if location is None:
            return None
        offset, size = location
        with self.path.open("rb") as stream:
            stream.seek(offset)
            data = stream.read(size)
        if len(data) != size:
            raise ValueError("Truncated value")
        return data.decode("utf-8")

    def delete(self, key):
        self._encode_key(key)
        if key not in self.index:
            return False
        self._append(key, "", 1)
        return True

    def items(self):
        for key in self.index:
            yield key, self.get(key)

    def rebuild_index(self):
        self.index = self._scan()

    def check(self):
        return self._scan() == self.index

    def compact(self):
        """Переписывает живые записи и заменяет исходный файл после проверки."""
        if not self.check():
            raise ValueError("Index differs from file; reopen database")
        fd, name = tempfile.mkstemp(prefix=self.path.name + ".", suffix=".tmp",
                                    dir=self.path.parent)
        temporary = Path(name)
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(MAGIC)
                fresh_index = {}
                for key, value in self.items():
                    kb, vb = key.encode("utf-8"), value.encode("utf-8")
                    stream.write(RECORD.pack(len(kb), len(vb), 0))
                    stream.write(kb)
                    fresh_index[key] = (stream.tell(), len(vb))
                    stream.write(vb)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self.path)
            self.index = fresh_index
        finally:
            temporary.unlink(missing_ok=True)


def execute(db, args):
    if not args:
        raise ValueError("Missing command")
    command, *params = args
    expected = {"put": 2, "get": 1, "delete": 1, "list": 0,
                "check": 0, "compact": 0, "demo": 0}
    if command not in expected or len(params) != expected[command]:
        raise ValueError("Commands: put KEY VALUE | get KEY | delete KEY | list | check | compact | demo")
    if command == "put":
        db.put(*params)
        print("OK")
    elif command == "get":
        value = db.get(params[0])
        print("NOT FOUND" if value is None else value)
    elif command == "delete":
        print("DELETED" if db.delete(params[0]) else "NOT FOUND")
    elif command == "list":
        for key, value in db.items():
            print(f"{key} => {value}")
    elif command == "check":
        if not db.check():
            raise ValueError("Index differs from file")
        print("OK")
    elif command == "compact":
        before = db.path.stat().st_size
        db.compact()
        print(f"COMPACT {before} -> {db.path.stat().st_size} bytes")
    elif command == "demo":
        db.put("student:101", "Anna;Group=IT-31")
        db.put("student:102", "Boris;Group=IT-31")
        db.put("student:101", "Anna;Group=IT-32")
        print("101 =", db.get("student:101"))
        print("Delete 102:", db.delete("student:102"))
        execute(db, ["check"])
        execute(db, ["compact"])
        execute(db, ["list"])


def main():
    import argparse
    import shlex
    import sys
    parser = argparse.ArgumentParser(description="TinyDB - собственная файловая БД")
    parser.add_argument("--file", default="students.tdb", help="Путь к базе")
    parser.add_argument("command", nargs="*", help="Без команды открывается консоль")
    args = parser.parse_args()
    try:
        db = TinyDB(args.file)
        if args.command:
            execute(db, args.command)
            return 0
        print("TinyDB | put KEY VALUE | get KEY | delete KEY | list | check | compact | demo | exit")
        print('Строки с пробелами заключайте в двойные кавычки. База:', db.path)
        while True:
            try:
                line = input("tinydb> ")
            except EOFError:
                break
            if line.strip() == "exit":
                break
            if not line.strip():
                continue
            try:
                execute(db, shlex.split(line))
            except (OSError, ValueError, TypeError) as error:
                print(f"Error: {error}", file=sys.stderr)
        return 0
    except (OSError, ValueError, TypeError) as error:
        print(f"TinyDB error: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
