"""Сборка комплекта модуля 7 под Windows. Входные файлы не исполняются."""
import ast
import hashlib
import msvcrt
import os
import re
import sys
import tempfile
import time
import zipfile
import shutil
from datetime import datetime
from pathlib import Path


TOOLS = Path(__file__).resolve().parent
ROOT = TOOLS.parent
INPUT = ROOT / "INPUT"
CONFIG = """DB_CONFIG = {
    'host': os.environ['DB_HOST'],
    'port': int(os.environ['DB_PORT']),
    'user': os.environ['DB_USER'],
    'password': os.environ['DB_PASSWORD'],
    'database': os.environ['DB_NAME'],
    'charset': 'utf8mb4',
    'collation': 'utf8mb4_unicode_ci',
    'autocommit': True,
}"""


def check(ok, message):
    if not ok:
        raise ValueError(message)


def read(path):
    try:
        return path.read_text(encoding="utf-8-sig")
    except UnicodeDecodeError:
        return path.read_text(encoding="cp1251")


def prepare_demo(source):
    source = re.sub(r"(?m)^(#.*?coding[:=]\s*)[-\w.]+", r"\g<1>utf-8", source, count=1)
    tree = ast.parse(source, "demo.py")
    values = {node.targets[0].id: node for node in tree.body if isinstance(node, ast.Assign)
              and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name)}
    strings = " ".join(n.value for n in ast.walk(tree) if isinstance(n, ast.Constant)
                       and isinstance(n.value, str)).lower()
    required = ("user_id", "failed_attempts", "is_blocked", "password_hash")
    check(all(key in strings for key in required) and "hashlib.sha256(" in source
          and "mysql.connector.connect(**DB_CONFIG)" in source and "import os" in source
          and {"DB_CONFIG", "CAPTCHA_DIR", "CAPTCHA_FILES"} <= values.keys(),
          "demo.py отличается от образца. Нужны mysql.connector, DB_CONFIG, SHA256, "
          "CAPTCHA_DIR и поля user_id, failed_attempts, is_blocked, password_hash.")
    lines = source.splitlines()
    replacements = {"DB_CONFIG": CONFIG, "CAPTCHA_DIR":
                    "CAPTCHA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'assets')",
                    "CAPTCHA_FILES": 'CAPTCHA_FILES = ["1.png", "2.png", "3.png", "4.png"]'}
    for key in sorted(replacements, key=lambda k: values[k].lineno, reverse=True):
        node = values[key]
        lines[node.lineno - 1:node.end_lineno] = [replacements[key]]
    result = "\n".join(lines) + "\n"
    # В раннем образце при ошибке в логине отсутствовала строка счётчика.
    result = result.replace("    attempts = cursor.fetchone()[0]\n",
                            "    row = cursor.fetchone()\n    if row is None:\n"
                            "        cursor.close()\n        conn.close()\n        return False\n"
                            "    attempts = row[0]\n")
    compile(result, "demo.py", "exec")
    return result


def prepare_api(source):
    tree = ast.parse(source, "myapi.py")
    blocks = [n for n in tree.body if isinstance(n, ast.Assign)
              and any(isinstance(v, ast.Name) and v.id == "DB_CONFIG" for v in n.targets)]
    check(len(blocks) == 1 and "pymysql" in source and "FastAPI" in source
          and re.search(r"""@app\.get\(\s*["']/notes["']""", source),
          "Для myapi.py ожидаются FastAPI, /notes, PyMySQL и DB_CONFIG.")
    lines = source.splitlines()
    node = blocks[0]
    lines[node.lineno-1:node.end_lineno] = ["""DB_CONFIG = {
    "host": os.environ["DB_HOST"],
    "port": int(os.environ.get("DB_PORT", "3306")),
    "user": os.environ["DB_USER"],
    "password": os.environ["DB_PASSWORD"],
    "database": os.environ["DB_NAME"],
    "charset": "utf8mb4",
    "cursorclass": pymysql.cursors.DictCursor,
    "connect_timeout": 4,
}"""]
    if not any(isinstance(n, ast.Import) and any(x.name == 'os' and x.asname is None for x in n.names)
               for n in tree.body):
        lines.insert(node.lineno - 1, "import os\n")
    result = "\n".join(lines) + "\n"
    result = re.sub(r"(?i)(\bn\.id_user\s*=\s*u\.)id\b", r"\g<1>user_id", result)
    result = re.sub(r"(?i)\bu\.id(\s*=\s*n\.id_user\b)", r"u.user_id\1", result)
    check(re.search(r"(?i)\bu\.user_id\b", result), "В API отсутствует связь notes с users.user_id.")
    compile(result, "myapi.py", "exec")
    return result


PARTS = TOOLS / "packages"
PART_LIMIT = 20_000_000


def export_github():
    # Только файлы сборщика, VPN.txt и проверенные части офлайн-поставки.
    source, prefix = find_source([ROOT, INPUT])
    output = ROOT / "GitHub"
    if output.exists():
        raise ValueError("Папка GitHub уже есть. Для новой копии распакуйте сборщик в свободную папку.")
    with tempfile.TemporaryDirectory(prefix="publish_", dir=TOOLS) as temp:
        target = Path(temp) / "GitHub"
        (target / "INPUT").mkdir(parents=True)
        packages = target / "_tools" / "packages"
        packages.mkdir(parents=True)
        for f in (ROOT / "VPN.txt", ROOT / "СОБРАТЬ.cmd", TOOLS / "build.py", TOOLS / "project.zip",
                  *(TOOLS / "runtime" / name for name in (
                      "python.exe", "python312.dll", "python312._pth", "python312.zip",
                      "vcruntime140.dll", "vcruntime140_1.dll", "LICENSE.txt"))):
            dst = target / f.relative_to(ROOT)
            dst.parent.mkdir(exist_ok=True, parents=True)
            shutil.copyfile(f, dst)
        archive = zipfile.ZipFile(source) if source.is_file() else None
        index = 0
        print("Подготовка файлов для GitHub…", flush=True)
        try:
            for name, digest in HASHES.items():
                stream = archive.open(prefix + name) if archive else (source / name).open("rb")
                with stream:
                    h = hashlib.sha256()
                    for part in range(1, 200):
                        block = stream.read(PART_LIMIT)
                        if not block:
                            break
                        h.update(block)
                        index += 1
                        (packages / f"{index:03d}.bin").write_bytes(block)
                    check(h.hexdigest() == digest, f"Другая версия {name}. Требуется исходный full.zip.")
        finally:
            if archive:
                archive.close()
        target.rename(output)
    print("Для загрузки перетащите содержимое папки GitHub в приватный репозиторий.", flush=True)
    return output


def import_parts(folder):
    # Номер следующей части определяет порядок файлов в HASHES.
    print("Восстанавливаю пакеты из GitHub и сверяю SHA-256…", flush=True)
    index = 0
    for name, digest in HASHES.items():
        dest = folder / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        h = hashlib.sha256()
        with dest.open("wb") as target:
            while True:
                index += 1
                src = PARTS / f"{index:03d}.bin"
                check(src.is_file() and 0 < src.stat().st_size <= PART_LIMIT,
                      f"Проверьте часть {src.name} в _tools/packages. Скачайте проект целиком.")
                with src.open("rb") as stream:
                    while block := stream.read(1024 * 1024):
                        h.update(block)
                        target.write(block)
                if h.hexdigest() == digest:
                    break
                check(src.stat().st_size == PART_LIMIT, f"Ошибка сверки {name}. Скачайте проект заново.")
    print("Все файлы офлайн-поставки проверены.", flush=True)


def find_source(paths):
    # Берём только локальный комплект с образами и пакетами. Модули из него не запускаются.
    options = []
    for path in paths:
        if path.is_file() and path.suffix.lower() == ".zip":
            options.append(path)
        elif path.is_dir():
            options.extend((path / "full.zip", path / "full", path))
    for base in (ROOT, ROOT.parent, Path.home() / "Downloads"):
        options.extend([base / "full.zip", base / "full"])
    for item in dict.fromkeys(options):
        if item.is_dir() and all((item / key).is_file() for key in HASHES):
            return item, ""
        if item.is_file() and item.suffix.lower() == ".zip":
            try:
                with zipfile.ZipFile(item) as src:
                    names = set(src.namelist())
                    for ref in sorted(names):
                        suffix = "import/images/mysql-8.4.tar"
                        if ref.endswith(suffix):
                            prefix = ref[:-len(suffix)]
                            if all(prefix + key in names for key in HASHES):
                                return item, prefix
            except (OSError, zipfile.BadZipFile):
                continue
    raise ValueError("Положите исходный full.zip с папкой import рядом с СОБРАТЬ.cmd или в INPUT и повторите запуск.")


def import_packages(folder):
    if PARTS.is_dir():
        return import_parts(folder)
    archive, prefix = PACKAGE_SOURCE
    print("Копирую и проверяю файлы из", archive, flush=True)
    src = zipfile.ZipFile(archive) if archive.is_file() else None
    try:
        for name, digest in HASHES.items():
            dest = folder / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            data = src.open(prefix + name) if src else (archive / name).open("rb")
            with data as part, dest.open("wb") as target:
                h = hashlib.sha256()
                while block := part.read(1024 * 1024):
                    h.update(block)
                    target.write(block)
                check(h.hexdigest() == digest, f"Другая версия {name}. Нужен исходный full.zip с офлайн-пакетами.")
    finally:
        if src:
            src.close()


def correct_digest(file, digest):
    if file.is_symlink() or not file.is_file():
        return False
    with file.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest() == digest


# Структура внутренней MySQL. При чтении дампа используются только описания
# столбцов и константы из INSERT. SET, DROP, ALTER, триггеры и процедуры не исполняются.
COLUMNS = {table: names.split() for table, names in {
    "customers": "id name inn address phone type",
    "products": "id code name",
    "materials": "id code name price",
    "operations": "id code name price time_norm",
    "product_materials": "product_id material_id quantity",
    "product_operations": "product_id operation_id quantity",
    "orders": "id order_number order_date customer_id total_amount",
    "order_items": "id order_id product_id quantity price discount sum",
    "users": "user_id login password_hash role failed_attempts is_blocked",
    "notes": "id title content id_user created_at"
}.items()}
QUOTED = r"'(?:[^'\\]|\\.|'')*'"
FRAGMENT = re.compile(QUOTED + r"|--(?=\s)[^\n]*|#[^\n]*|/\*.*?\*/|;", re.S)
TOKEN = re.compile(QUOTED + r"|-?\d+(?:\.\d+)?|NULL|SHA2\(\s*(" + QUOTED + r")\s*,\s*256\s*\)", re.I | re.S)
ALIASES = {"users": {"id": "user_id", "attempts": "failed_attempts", "blocked": "is_blocked"},
           "notes": {"user_id": "id_user"}, "customers": {"addres": "address"}}


def chunks(source):
    start, current = 0, []
    for m in FRAGMENT.finditer(source):
        current.append(source[start:m.start()])
        token = m[0]
        if token == ";":
            yield "".join(current).strip()
            current.clear()
        elif token.startswith("'"):
            current.append(token)
        else:
            current.append(" ")
        start = m.end()
    yield ("".join(current) + source[start:]).strip()


def quoted(text):
    return "'" + text.replace("\\", "\\\\").replace("'", "''").replace("\0", "\\0") + "'"


def unquote(text):
    escapes = {"n": "\n", "r": "\r", "t": "\t", "0": "\0", "b": "\b", "Z": "\x1a"}
    def convert(m):
        return "'" if m[0] == "''" else escapes.get(m[0][1], m[0][1])
    return re.sub(r"''|\\.", convert, text[1:-1], flags=re.S)


def literal(match):
    token = match[0]
    if token.upper() == "NULL":
        return "NULL"
    if match[1]:
        return quoted(hashlib.sha256(unquote(match[1]).encode()).hexdigest())
    if not token.startswith("'"):
        return token
    value = unquote(token)
    # В некоторых учебных экспортах русский текст был повторно закодирован как latin1.
    if "Ð" in value or "Ñ" in value:
        try:
            packed = bytes(ord(c) if ord(c) < 256 else c.encode("cp1252")[0] for c in value)
            fixed = packed.decode("utf-8")
            if re.search("[А-Яа-яЁё]", fixed):
                value = fixed
        except UnicodeError:
            pass
    return quoted(value)


def parse_values(text, columns, name):
    pos = 0
    def expect(char):
        nonlocal pos
        while pos < len(text) and text[pos].isspace():
            pos += 1
        check(text.startswith(char, pos), f"Проверьте значения INSERT для {name}.")
        pos += len(char)
    while pos < len(text):
        expect("(")
        record = {}
        for index, key in enumerate(columns):
            if index:
                expect(",")
            expect("")
            token = TOKEN.match(text, pos)
            check(token, f"Неподдерживаемое значение INSERT в {name}, столбец {key}.")
            record[key] = literal(token)
            pos = token.end()
        expect(")")
        yield record
        expect("")
        if pos < len(text):
            expect(",")
            check(pos < len(text), "Незавершённый INSERT для " + name)


def decode_sql(source):
    schema, data = {}, {}
    for sql in chunks(source.lstrip("\ufeff")):
        if not sql:
            continue
        match = re.match(r"(?is)^(CREATE\s+TABLE(?:\s+IF\s+NOT\s+EXISTS)?|INSERT(?:\s+IGNORE)?\s+INTO)"
                         r"\s+(?:[\w\x60]+\.)?[\x60]?(\w+)[\x60]?\s*(.*)$", sql)
        if not match:
            check(not re.match(r"(?is)^(?:INSERT|REPLACE|UPDATE|DELETE|LOAD\s+DATA|TRUNCATE)\b", sql),
                  "Неизвестный формат изменения данных. Нужен экспорт с INSERT INTO ... VALUES.")
            continue
        table = match[2].lower()
        check(table in COLUMNS, "В SQL есть таблица вне учебной схемы: " + table)
        def align(names):
            names = [ALIASES.get(table, {}).get(n, n) for n in names]
            check(names and len(set(names)) == len(names)
                  and set(names) <= set(COLUMNS[table]), "Другие столбцы в таблице " + table)
            return names
        body = match[3]
        if match[1].lower().startswith("create"):
            plain = re.sub(QUOTED, "''", body).replace(chr(96), "").lower()
            names = re.findall(r"(?:\(|,)\s*(\w+)\s+(?:tinyint|smallint|int|bigint|varchar|char|"
                               r"decimal|numeric|float|double|longtext|text|enum|date|datetime|timestamp|bool)\b", plain)
            names = align(names)
            needed = set(COLUMNS[table])
            if table == "users":
                needed = {"user_id", "login"}
            check(needed <= set(names), f"В {table} нет полей " + ", ".join(sorted(needed - set(names))))
            check(table not in schema, f"В дампе повторяется структура таблицы {table}.")
            schema[table] = names
            continue
        parts = re.match(r"(?is)^(?:\(([^()]*)\)\s*)?VALUES\s*(.+)$", body)
        check(parts, "Неподдерживаемый формат INSERT в " + table)
        if parts[1]:
            names = align([name.strip().strip(chr(96)).lower() for name in parts[1].split(",")])
        else:
            names = schema.get(table, COLUMNS[table])
        data.setdefault(table, []).extend(parse_values(parts[2], names, table))
    check(schema or data, "Нет знакомых таблиц MySQL.")
    return schema, data


def complete(table, rows):
    names = COLUMNS[table]
    next_id = 1
    for row in rows:
        first = names[0]
        if first in ("id", "user_id") and table != "customers":
            row.setdefault(first, str(next_id))
            ident = row[first].strip("'")
            check(ident.isdecimal() and 0 < int(ident) < 2147483647, "Некорректный ключ в " + table)
            row[first] = str(int(ident))
            next_id = max(next_id, int(ident) + 1)
        if table == "users":
            row.setdefault("password_hash", "''")
            row.setdefault("role", "'Пользователь'")
            row.setdefault("failed_attempts", "0")
            row.setdefault("is_blocked", "0")
            check(row["role"] in ("'Пользователь'", "'Администратор'")
                  and row["failed_attempts"].strip("'").isdecimal()
                  and row["is_blocked"].strip("'") in ("0", "1"), "Некорректная роль или блокировка в users.")
            check(row.get("login", "").startswith("'") and unquote(row["login"]).strip()
                  and len(unquote(row["login"])) <= 50,
                  "Проверьте логины пользователей.")
            check(row["password_hash"].startswith("'") and len(unquote(row["password_hash"])) <= 64,
                  "Поле password_hash должно быть строкой не длиннее 64 символов.")
        if table == "notes" and row.get("created_at", "NULL") != "NULL":
            day = row["created_at"].strip("'").split(" ")[0]
            datetime.strptime(day, "%Y-%m-%d")
            row["created_at"] = quoted(day)
        check(set(row) == set(names), f"В INSERT для {table} не хватает полей " + ", ".join(sorted(set(names)-set(row))))
    check(rows, "Пустой INSERT в " + table)


def prepare_sql(inputs, init):
    template = read(init)
    schema, baseline = decode_sql(template)
    check(schema.keys() == baseline.keys() == COLUMNS.keys(), "Повреждён шаблон таблиц MySQL.")
    for name in COLUMNS:
        complete(name, baseline[name])

    # Без второго модуля достаточно двух таблиц. Учитываем и отдельный
    # файл структуры (без INSERT), и экспорт с производственными данными.
    core = {"users", "notes"}
    production = inputs.get("_production") or (inputs.keys() & (COLUMNS.keys() - core))
    data = {t: [row.copy() for row in inputs.get(t, baseline[t])]
            for t in COLUMNS if production or t in core}

    # В полном шаблоне есть дополнительные тестовые логины. Если таблицу
    # users не передали, берём только авторов встроенных заметок без паролей.
    authors = {note["id_user"] for note in baseline["notes"] if note["id_user"] != "NULL"}
    defaults = [dict(row, password_hash="''") for row in baseline["users"] if row["user_id"] in authors]
    if "users" not in inputs:
        data["users"] = defaults.copy()
    for table, records in data.items():
        complete(table, records)

    users = data["users"]
    def key(row):
        return unquote(row["login"]).rstrip().casefold()

    by_login = {key(r): r for r in users}
    check(len(by_login) == len(users), "Повторяющийся логин в users.")

    def ensure(base):
        login = key(base)
        if login not in by_login:
            ident = max(int(r["user_id"]) for r in users) + 1
            check(ident <= 2147483647, "Нет свободного ключа для новой учётной записи.")
            row = dict(base, user_id=str(ident))
            users.append(row)
            by_login[login] = row
        return by_login[login]

    # Для встроенных заметок связываем каждого автора по его логину.
    # Для загруженных заметок ключи пользователей остаются как в файле.
    if "notes" not in inputs:
        ids = {x["user_id"]: ensure(x)["user_id"] for x in defaults}
        ids["NULL"] = "NULL"
        for note in data["notes"]:
            note["id_user"] = ids[note["id_user"]]
    elif "users" in inputs:
        assigned = {row["user_id"] for row in users} | {"NULL"}
        check(all(n["id_user"].strip("'") in assigned for n in data["notes"]),
              "В исходном файле заметка ссылается на отсутствующего пользователя.")

    # Учебный администратор только в новой копии. Существующий ключ
    # сохраняется в том числе у администратора, написавшего заметки.
    admin = ensure({"login": "'admin'"})
    admin.update(login="'admin'", password_hash=quoted(hashlib.sha256(b"123456").hexdigest()),
                 role="'Администратор'", failed_attempts="0", is_blocked="0")
    for table, records in data.items():
        keys = COLUMNS[table][:2 if table.startswith("product_") else 1]
        unique = {tuple(r[k].strip("'") for k in keys) for r in records}
        check(len(unique) == len(records), "Повтор первичного ключа в " + table)
    for child, field, parent, target in [
        ("notes","id_user","users","user_id"), ("orders","customer_id","customers","id"),
        ("order_items","order_id","orders","id"), ("order_items","product_id","products","id"),
        ("product_materials","product_id","products","id"), ("product_materials","material_id","materials","id"),
        ("product_operations","product_id","products","id"), ("product_operations","operation_id","operations","id")
    ]:
        if child not in data:
            continue
        valid = {row[target].strip("'") for row in data[parent]}
        check(all(row[field] == "NULL" or row[field].strip("'") in valid for row in data[child]),
              f"{child}.{field} ссылается на отсутствующую запись в {parent}.")
    ddl = [cmd for cmd in chunks(template) if cmd.upper().startswith("CREATE TABLE")]
    check(len(ddl) == len(COLUMNS), "Повреждён шаблон таблиц MySQL.")
    blocks = ["SET NAMES utf8mb4;"] + [cmd + ";" for table, cmd in zip(schema, ddl) if table in data]
    for table, table_rows in data.items():
        fields = COLUMNS[table]
        header = "INSERT INTO " + table + " (" + ", ".join(fields) + ") VALUES\n"
        records = ["(" + ", ".join(row[k] for k in fields) + ")" for row in table_rows]
        blocks.append(header + ",\n".join(records) + ";")
    return "\n\n".join(blocks) + "\n"




HASHES = {
    "import/apt/fontconfig-config_2.15.0-2.3_amd64.deb": "0475c00d02660c07a15085051818625331bb502e053242106aaaa1f2ddb41225",
    "import/apt/fonts-dejavu-core_2.37-8_all.deb": "86635b3d25b3655fc11cb3ecc3af59f0bf19643b02b94f2de48bd10253cdba12",
    "import/apt/fonts-dejavu-mono_2.37-8_all.deb": "3003e98a5debfdeadc7040a7f715fe9fe6fb67f68deacf6049b54e30f07fc014",
    "import/apt/libbrotli1_1.1.0-2+deb13u1_amd64.deb": "db46824c60fee46aff3cc0be3e5f736bc606cae669b1fb17516a41e8073251a9",
    "import/apt/libexpat1_2.9.0-1~deb13u1_amd64.deb": "feff874772cae904ae4d24e917b35664952bec4b4ae9100a4edda5a7fa746832",
    "import/apt/libfontconfig1_2.15.0-2.3_amd64.deb": "7ae91ec59857cc8e375eb2bdd371a4a69daea38f7787d06d474a847867d852b1",
    "import/apt/libfreetype6_2.13.3+dfsg-1+deb13u2_amd64.deb": "b57a449c874f2cc126a48149daa27b8d1a8935fbf1609ccfe28ca1610d00ee29",
    "import/apt/libpng16-16t64_1.6.48-1+deb13u6_amd64.deb": "0f8034d1c2547760430c81e8d87e5d6acd533a3493c80cf76dbecd0343b6773c",
    "import/apt/libtcl8.6_8.6.16+dfsg-1_amd64.deb": "7cfa070ca822e572a91bf1719f6ac7d9b464dc8da4142ea68cbd31aeac2fc52a",
    "import/apt/libtk8.6_8.6.16-1_amd64.deb": "1241ce0b77475093756dd1ac8063f4d8de90e64146583c3a8fc47802627456ef",
    "import/apt/libx11-6_2%3a1.8.12-1_amd64.deb": "b5a3fd3bf8c8fd0364bfb9bea00dcba7fc301229bd02dded084632d31f5b0fb3",
    "import/apt/libx11-data_2%3a1.8.12-1_all.deb": "c54f87069888f80ba4da586da6147d74c7598ccdd8b90906dbc4271fa414c738",
    "import/apt/libxau6_1%3a1.0.11-1_amd64.deb": "689a9f0e0ba3e2c65431f864871e303ee904de69dd28abfc462663fae030227f",
    "import/apt/libxcb1_1.17.0-2+b1_amd64.deb": "5c222a72d11b866447da31693254f738430726e3e065a384e82687b2fd2f978b",
    "import/apt/libxdmcp6_1%3a1.1.5-1_amd64.deb": "0740dc760916b2008b45417a42a8fd7dd5de370fb57d31373f15034cda8acf0b",
    "import/apt/libxext6_2%3a1.3.4-1+b3_amd64.deb": "fc618ec40465e5ce48622606299cb47833efc3fb235ba15543b81f850722f443",
    "import/apt/libxft2_2.3.6-1+b4_amd64.deb": "0226da7b9186ab7a9f78efcbbefa7ce3b3b398745e1909e124a3d58471fa0edc",
    "import/apt/libxrender1_1%3a0.9.12-1_amd64.deb": "9d042dfd5e613be1e02e6ddd0c5c4adef19c5eb08f6db838c2eba672c496dca4",
    "import/apt/libxss1_1%3a1.2.3-1+b3_amd64.deb": "302d4a97800429fa0d67ae2e0e8e3adc1228b12d25d3d3cca6c9d24eeff40a6c",
    "import/apt/x11-common_1%3a7.7+24+deb13u1_all.deb": "57a981938506b26dc552f19cafeaa8c04e9b59dc7508509151f8507a9d4e5f24",
    "import/images/mysql-8.4.tar": "63514b7698da8ba6021ea7f61df7b1f7e291264bc7c3bc2db6527eb35ebc8ac9",
    "import/images/python-3.12-slim.tar": "9ea0ec510fb860a394f0900a69d86e85e3904f39eded3859eaba4433179c0b14",
    "import/pip/annotated_types-0.8.0-py3-none-any.whl": "f072f4d804ea359e4eaf198b1af7a8b0943881a87f31bb764f8bf219bb9419e0",
    "import/pip/anyio-4.16.0-py3-none-any.whl": "c66ae634e0b8228396b801741beb3294326d4b6102f7bba4041c0dfb58c29026",
    "import/pip/cffi-2.1.1-cp312-cp312-manylinux2014_x86_64.manylinux_2_17_x86_64.whl": "c1453022f490d2459a11819d83ad1d586e9ff65a12ac3e705ffebd46d3685dcf",
    "import/pip/click-8.5.1-py3-none-any.whl": "8bb5376d2006950386f8c6427613334a2acadc5f559cb80e638d00b4df957e37",
    "import/pip/cryptography-44.0.0-cp39-abi3-manylinux_2_28_x86_64.whl": "f53c2c87e0fb4b0c00fa9571082a057e37690a8f12233306161c8f4b819960b7",
    "import/pip/fastapi-0.115.6-py3-none-any.whl": "e9240b29e36fa8f4bb7290316988e90c381e5092e0cbe84e7818cc3713bcf305",
    "import/pip/h11-0.16.0-py3-none-any.whl": "63cf8bbe7522de3bf65932fda1d9c2772064ffb3dae62d55932da54b31cb6c86",
    "import/pip/httptools-0.9.0-cp312-cp312-manylinux1_x86_64.manylinux_2_28_x86_64.manylinux_2_5_x86_64.whl": "3e3201fe4d46e0d15d7ff9fafc94a605da9eb82d2c5b9837f0368acb325481f1",
    "import/pip/idna-3.22-py3-none-any.whl": "31a31af1332d71003834bba75d6ace36b5c68932a27e803d745d3fb0e78988e4",
    "import/pip/mysql_connector_python-26.10.0-cp312-cp312-manylinux_2_28_x86_64.whl": "2f6d6e37eb1d2d5e47054d84eb5ceeb02d3d960d87fac549acece3dda4caa504",
    "import/pip/pillow-13.0.0-cp312-cp312-manylinux_2_27_x86_64.manylinux_2_28_x86_64.whl": "42d63be3af4f9b951b199b0a9d23365d37ab14687e6d77b74940432c8515c4ca",
    "import/pip/pycparser-3.12-py3-none-any.whl": "a076f3f489b39b43ed13563a1dafe42447445bec2e294154ec5c57fcdda4c85e",
    "import/pip/pydantic-2.14.4-py3-none-any.whl": "653a2ad9f6d8858529c77c72717d0ea991d6c6837fe683246b2f4b2bbfc3fadc",
    "import/pip/pydantic_core-2.50.5-cp312-cp312-manylinux2014_x86_64.manylinux_2_17_x86_64.whl": "470bbc2495367f60d3ca849a8039e4c164701d10637e7743f4427d92651bdb6d",
    "import/pip/PyMySQL-1.1.1-py3-none-any.whl": "4de15da4c61dc132f4fb9ab763063e693d521a80fd0e87943b9a453dd4c19d6c",
    "import/pip/python_dotenv-1.2.4-py3-none-any.whl": "42269a8a5b3fd54ffa6f3d84b18abed50064717576b4ecf03dc4a55d8aa04fdc",
    "import/pip/pyyaml-6.0.5-cp312-cp312-manylinux2014_x86_64.manylinux_2_17_x86_64.manylinux_2_28_x86_64.whl": "16aa9de7f6e3f71936a4bd131b00fe968a35c5964ae7a2af6395c69686860426",
    "import/pip/starlette-0.41.3-py3-none-any.whl": "44cedb2b7c77a9de33a8b74b2b90e9f50d11fcf25d8270ea525ad71a25374ff7",
    "import/pip/typing_extensions-4.16.0-py3-none-any.whl": "481caa481374e813c1b176ada14e97f1f67a4539ce9cfeb3f350d78d6370c2e8",
    "import/pip/typing_inspection-0.4.5-py3-none-any.whl": "bc210535442b39e1bf2805e0c7a17dfd6a4ace760c84c7f7d16245d23a6b1c39",
    "import/pip/uvicorn-0.34.0-py3-none-any.whl": "023dc038422502fa28a09c7a30bf2b6991512da7dcdb8fd35fe57cfc154126f4",
    "import/pip/uvloop-0.24.0-cp312-cp312-manylinux2014_x86_64.manylinux_2_17_x86_64.manylinux_2_28_x86_64.whl": "d4b46b9b381bdab5fcd12b0757a96333c8c89b5ea97613a73b71f9ffef8d9956",
    "import/pip/watchfiles-1.3.0-cp310-abi3-manylinux_2_17_x86_64.manylinux2014_x86_64.whl": "b5768b49e426fd5b550b012c866db347cdf15c398ef98dc557b6e6b72fa74cd1",
    "import/pip/websockets-17.4-cp312-cp312-manylinux1_x86_64.manylinux_2_28_x86_64.manylinux_2_5_x86_64.whl": "9ae1429ee9e52b139167ed0169757806a27ed7307e942e8c62037a9184e9843b"
}
FILES = {
    "load_images.bat",
    ".env", ".env.example", ".dockerignore", "Dockerfile", "docker-compose.yml",
    "demo.py", "app/myapi.py", "start_demo.bat", "config.xlaunch", "requirements.txt",
    "requirements-demo.txt", "sql/01_init.sql", "scripts/backup_db.sh",
    "scripts/install_cron.sh", "scripts/restore_db.sh",
    *(f"assets/{i}.png" for i in range(1, 5))
}
FOLDERS = {"app", "assets", "backups", "scripts", "sql"}
SKIP = {".git", "__pycache__", "venv", ".venv", "node_modules", ".idea", ".vscode",
        "__macosx", "_tools", "runtime", "backup", "backups"}
SUFFIXES = (".py", ".sql", ".py.txt", ".sql.txt", "1.png", "2.png", "3.png", "4.png")
LIMIT = 16 * 1024 * 1024


def open_folder(directory):
    try:
        os.startfile(str(directory))
    except OSError:
        print("Откройте папку вручную:", directory)


def collect(paths):
    found = set()
    for path in paths:
        check(not path.is_symlink() and not path.is_junction(), "Выберите обычную папку с заданием.")
        if path.is_dir():
            for base, folders, files in os.walk(path, followlinks=False):
                folders[:] = [f for f in folders if f.lower() not in SKIP
                              and not f.startswith("ГОТОВО") and not (Path(base)/f).is_junction()
                              and not (Path(base)/f).is_symlink()]
                found.update(Path(base)/f for f in files if f.lower().endswith(SUFFIXES + (".zip", ".rar", ".7z")))
        elif path.is_file() and path.name.lower().endswith(SUFFIXES + (".zip", ".rar", ".7z")):
            found.add(path)
    sources = []
    for path in sorted(found):
        if not path.is_symlink() and path.is_file():
            st = path.stat()
            sources.append((path, st.st_size, st.st_mtime_ns))
    return sources


def wait_for_sources(paths, interactive):
    previous, opened = None, False
    while True:
        try:
            snapshot = collect(paths)
        except (FileNotFoundError, PermissionError):
            if not interactive:
                raise
            time.sleep(0.5)
            previous = None
            continue
        if not interactive:
            return snapshot
        if previous != snapshot:
            previous = snapshot
            changed = time.monotonic()
            if snapshot:
                print("Жду окончания копирования…", flush=True)
            elif paths == [INPUT]:
                if not opened:
                    open_folder(INPUT)
                    opened = True
                print("Перенесите в INPUT выданные файлы или нажмите Enter для сборки готового образца.", flush=True)
            else:
                raise ValueError("В выбранной папке нет исходников .py, .sql или ZIP.")
        if not snapshot and sys.stdin.isatty() and msvcrt.kbhit() and msvcrt.getwch() == "\r":
            return []
        if snapshot and time.monotonic() - changed >= 3:
            return snapshot
        time.sleep(0.25)


def candidates(snapshot):
    remaining = 64 * 1024 * 1024
    for p, size, _ in snapshot:
        if p.suffix.lower() in (".rar", ".7z"):
            print(f"Архив {p.name} нужно предварительно распаковать.")
            continue
        if p.suffix.lower() == ".zip":
            with zipfile.ZipFile(p) as arc:
                for entry in arc.infolist():
                    name = entry.filename.replace("\\", "/")
                    if entry.is_dir() or not name.lower().endswith(SUFFIXES):
                        continue
                    if SKIP.intersection(name.lower().split("/")[:-1]):
                        continue
                    remaining -= entry.file_size
                    check(entry.file_size <= LIMIT and remaining >= 0, "Слишком большой набор исходников в ZIP.")
                    check(not entry.flag_bits & 1, "Распакуйте защищённый ZIP вручную.")
                    yield f"{p} / {name}", arc.read(entry)
        else:
            remaining -= size
            check(size <= LIMIT and remaining >= 0, f"Слишком большой файл {p.name}.")
            yield str(p), p.read_bytes()


def text_of(raw):
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16")
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return raw.decode("cp1251")


def assign(snapshot, interactive):
    if not snapshot:
        return {}
    options, problems = {}, []
    production = False
    has_schema = False
    for path, raw in candidates(snapshot):
        try:
            png = re.search(r"(?:^|[\\/])([1-4])\.png$", path, re.I)
            if path.lower().endswith(".png"):
                if not png:
                    continue
                check(raw.startswith(b"\x89PNG\r\n\x1a\n") and b"IEND" in raw[-16:], "Неверный формат PNG.")
                values = {"assets/" + png[1] + ".png": raw}
            else:
                source = text_of(raw).replace("\r\r\n", "\n").replace("\r\n", "\n").replace("\r", "\n")
                if path.lower().endswith((".py", ".py.txt")):
                    if "FastAPI" in source and "pymysql" in source.lower():
                        values = {"myapi.py": prepare_api(source)}
                    elif "tkinter" in source and "mysql" in source.lower():
                        values = {"demo.py": prepare_demo(source)}
                    else:
                        if path.lower().endswith(("demo.py", "main.py", "myapi.py")):
                            problems.append(f"{path} — не найдено совместимое приложение Tkinter или FastAPI.")
                        continue
                else:
                    schema, values = decode_sql(source)
                    if set(schema) - {"users", "notes"}:
                        production = True
                    if schema:
                        has_schema = True
                    for table, records in values.items():
                        complete(table, records)
                    if not values:
                        print("Структура таблиц проверена:", path)
            for name, value in values.items():
                group = options.setdefault(name, [])
                if not any(previous == value for _, previous in group):
                    group.append((path, value))
        except (ValueError, SyntaxError, KeyError) as error:
            problems.append(f"{path} — {error}")
    for error in problems:
        print("Не подключено:", error)
    check((set(options) - {f"assets/{i}.png" for i in range(1,5)}) or has_schema, "Не нашёл совместимых исходников. Нужны учебный проект Tkinter или экспорт MySQL в .sql.")
    result = {}
    chosen = set()
    for name in sorted(options):
        group = options[name]
        picked = [item for item in group if item[0] in chosen]
        if len(group) > 1 and len(picked) != 1:
            print(f"\nНайдены разные варианты для {name}.")
            for n, (path, _) in enumerate(group, 1):
                print(f"  {n}. {path}")
            check(interactive and sys.stdin.isatty(), "Уточните вариант " + name)
            answer = input("Введите номер нужного файла и нажмите Enter. ").strip()
            check(answer.isdecimal() and 1 <= int(answer) <= len(group), "Не выбран файл для " + name)
            path, value = group[int(answer)-1]
            chosen.add(path)
        else:
            path, value = picked[0] if picked else group[0]
        print("Использую", name, "из", path)
        result[name] = value
    if production:
        result["_production"] = True
    image_keys = [n for n in result if n.startswith("assets/")]
    check(len(image_keys) in (0, 4), "Передайте все 4 части капчи или уберите неполный набор.")
    if "myapi.py" not in result:
        print("API будет из встроенного проекта.")
    partial = "demo.py" not in result or not (set(result) & set(COLUMNS))
    if "demo.py" not in result:
        print("Окно входа будет из встроенного проекта.")
    if not set(result) & set(COLUMNS):
        print("Записи MySQL будут из встроенного проекта.")
    if problems or partial:
        check(interactive and sys.stdin.isatty(), "Не все исходники найдены. Проверьте сообщения выше.")
        print("Отсутствующие части можно взять из встроенного проекта.")
        answer = input("Enter — собрать с указанными заменами. Для отмены введите 0. ").strip()
        check(not answer, "Сборка отменена.")
    return result


def generate(folder, inputs):
    folder.mkdir()
    with zipfile.ZipFile(TOOLS / "project.zip") as template:
        check(set(template.namelist()) == FILES and len(template.infolist()) == len(FILES),
              "Состав шаблона изменён. Распакуйте архив заново.")
        for name in FOLDERS:
            (folder / name).mkdir()
        for name in FILES:
            (folder / name).write_bytes(template.read(name))

    # Пишем только в новую временную папку. Исходники остаются на месте.
    if "demo.py" in inputs:
        (folder / "demo.py").write_bytes(inputs["demo.py"].encode("utf-8"))
    api = folder / "app/myapi.py"
    api.write_bytes((inputs.get("myapi.py") or prepare_api(read(api))).encode("utf-8"))
    for n in range(1, 5):
        path = f"assets/{n}.png"
        if path in inputs:
            (folder / path).write_bytes(inputs[path])
    init = folder / "sql/01_init.sql"
    sql = prepare_sql(inputs, init)
    init.write_bytes(sql.encode("utf-8"))
    # Настоящие пароли экземпляра создаются только на локальном компьютере.
    secret = TOOLS / ".local-db"
    if not secret.exists():
        with secret.open("xb") as file:
            file.write(os.urandom(32))
    seed = secret.read_bytes()
    check(len(seed) == 32, "Не удалось прочитать локальные настройки базы.")
    volume = "bulatov7_off_" + hashlib.sha256(seed + init.read_bytes()).hexdigest()[:12]
    for name in (".env", ".env.example"):
        path = folder / name
        config, count = re.subn(r"(?m)^DB_VOLUME_NAME=.*$", "DB_VOLUME_NAME=" + volume, read(path))
        check(count == 1, f"Не найдена настройка тома в {name}.")
        if name == ".env":
            for key in ("MYSQL_PASSWORD", "MYSQL_ROOT_PASSWORD"):
                password = hashlib.sha256(seed + key.encode("ascii")).hexdigest()[:32]
                config = config.replace(key + "=GENERATE_ON_BUILD", key + "=" + password)
        path.write_bytes(config.encode("utf-8"))
    for name in ("app/myapi.py", "demo.py"):
        compile((folder / name).read_bytes(), name, "exec")
    schema, records = decode_sql(sql)
    check(set(schema) in ({"users", "notes"}, set(COLUMNS))
          and set(schema) == set(records), "Проверьте список таблиц в 01_init.sql.")
    check(all((folder / name).stat().st_size for name in FILES), "Найден пустой файл в full.")
    print(f"Таблиц {len(schema)}, пользователей {len(records['users'])}, заметок {len(records['notes'])}.")
    import_packages(folder)


def identical(old, new):
    # Не подмешиваем к новой сборке старые дампы и посторонние файлы.
    try:
        if not old.is_dir() or old.is_symlink() or old.is_junction():
            return False
        for parent in ["", *FOLDERS, "import", "import/apt", "import/pip", "import/images"]:
            target = old / parent
            if target.is_symlink() or target.is_junction() or not target.is_dir():
                return False
            if {p.name for p in target.iterdir()} != {p.name for p in (new / parent).iterdir()}:
                return False
        return all(not (old / name).is_symlink() and (old / name).is_file()
                   and (old / name).read_bytes() == (new / name).read_bytes() for name in FILES) and all(
                   correct_digest(old / n, d) for n, d in HASHES.items())
    except OSError:
        return False


def publish(stage):
    # Существующие папки не удаляются, даже если в них уже запускали проект.
    i = 1
    while True:
        dest = ROOT / ("ГОТОВО" if i == 1 else f"ГОТОВО ({i})")
        if dest.exists() or dest.is_symlink() or dest.is_junction():
            i += 1
            if (dest.is_dir() and not dest.is_symlink() and not dest.is_junction()
                    and {p.name for p in dest.iterdir()} == {"full"}
                    and identical(dest / "full", stage / "full")):
                return dest
            continue
        check(dest.parent == ROOT and stage.resolve().is_relative_to(TOOLS),
              "Не удалось проверить путь сборки.")
        try:
            stage.rename(dest)
            return dest
        except FileExistsError:
            i += 1


def main():
    args = sys.argv[1:]
    interactive = "--check" not in args
    if not interactive:
        args.remove("--check")
    if "--github" in args:
        output = export_github()
        if interactive:
            open_folder(output)
        return
    INPUT.mkdir(exist_ok=True)
    paths = [Path(arg).resolve() for arg in args] or [INPUT]
    print("Модуль 7   /   Сборка без интернета", flush=True)
    snapshot = wait_for_sources(paths, interactive)
    global PACKAGE_SOURCE
    PACKAGE_SOURCE = None if PARTS.is_dir() else find_source(paths + [p for p, _, _ in snapshot if p.suffix.lower() == ".zip"])
    inputs = assign(snapshot, interactive)
    with tempfile.TemporaryDirectory(prefix="stage_", dir=TOOLS) as temp:
        stage = Path(temp) / "result"
        stage.mkdir()
        generate(stage / "full", inputs)
        check(collect(paths) == snapshot, "Набор файлов изменился. Дождитесь копирования и запустите ещё раз.")
        output = publish(stage)
    print("Готово. Для сдачи берите только папку", output / "full", flush=True)
    if interactive:
        open_folder(output)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(0)
    except (OSError, ValueError, SyntaxError, KeyError, EOFError, RuntimeError, zipfile.BadZipFile) as error:
        print(f"\nСборка не завершена. {error}", file=sys.stderr)
        sys.exit(1)
