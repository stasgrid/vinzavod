"""In-memory reconciliation of two accounting registers. Python 3.11+."""
import csv
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import os
from pathlib import Path
import posixpath
from queue import Full, Queue
import re
from secrets import token_hex
from threading import Thread
from time import monotonic, time_ns
import unicodedata
from urllib.parse import urlsplit
from urllib.request import build_opener, ProxyHandler, Request
from xml.etree import ElementTree as ET
import zipfile
import zlib

MAX_BODY = 1024 * 1024
MAX_ROWS = 5000
MAX_COLUMNS = 256
NAMES = {"expected": "Ожидаемые документы", "received": "Полученные документы"}
HEADERS = {
    "party": {"контрагент", "поставщик", "party"},
    "document": {"документ", "номер документа", "№ документа", "номер", "document"},
    "amount": {"сумма", "сумма, руб.", "сумма руб.", "сумма (руб.)", "amount"},
}


class Invalid(ValueError):
    pass


def label(value):
    if not isinstance(value, str) or not value.strip() or len(value) > 250:
        raise Invalid("Заполните контрагента и номер документа текстом длиной до 250 символов.")
    return " ".join(unicodedata.normalize("NFC", value).split())


def kopecks(value):
    if not isinstance(value, str) or len(value) > 40:
        raise Invalid("Укажите сумму в рублях с точностью до копейки.")
    formatted = value.strip().replace("\u00a0", " ").replace("\u202f", " ")
    match = re.fullmatch(r"([+-]?)([0-9]+|[0-9]{1,3}(?: [0-9]{3})+)(?:[.,]([0-9]{1,2}))?", formatted)
    if not match:
        raise Invalid("Проверьте сумму. Пример допустимой записи — 12 450,75.")
    whole = match[2].replace(" ", "").lstrip("0") or "0"
    if len(whole) > 12:
        raise Invalid("Максимум 12 цифр в целой части суммы.")
    amount = int(whole) * 100 + int((match[3] or "").ljust(2, "0"))
    return -amount if match[1] == "-" else amount


def amount_text(amount):
    return f"{'-' if amount < 0 else ''}{abs(amount) // 100}.{abs(amount) % 100:02d}"


def validated(numbered, source):
    rows = {}
    seen = {}
    for number, item in numbered:
        try:
            if len(rows) >= MAX_ROWS:
                raise Invalid(f"В одном реестре поддерживается до {MAX_ROWS} документов.")
            if not isinstance(item, dict):
                raise Invalid("Требуется запись с контрагентом, номером и суммой.")
            party = label(item.get("party"))
            document = label(item.get("document"))
            amount = kopecks(item.get("amount"))
            key = (party.casefold(), document.casefold())
            if key in seen:
                raise Invalid(f"Повтор пары «контрагент + документ» из строки {seen[key]}.")
            seen[key] = number
            rows[key] = (party, document, amount)
        except Invalid as exc:
            raise Invalid(f"{source}, строка {number}. {exc}") from exc
    return rows


def reconcile(payload):
    registers = {}
    if not isinstance(payload, dict):
        raise Invalid("Передайте два реестра в формате JSON.")
    for key, name in NAMES.items():
        records = payload.get(key)
        if not isinstance(records, list):
            raise Invalid(f"Для реестра «{name}» нужен список записей.")
        registers[key] = validated(enumerate(records, 1), name)
    expected, received = registers["expected"], registers["received"]
    rows = []
    for key in dict.fromkeys((*expected, *received)):
        party, document, _ = expected.get(key) or received[key]
        planned = expected[key][2] if key in expected else 0
        actual = received[key][2] if key in received else 0
        if key not in expected:
            status = "unexpected"
        elif key not in received:
            status = "missing"
        else:
            status = "received" if planned == actual else "difference"
        rows.append(dict(party=party, party_key=key[0], document=document, expected_kopecks=planned,
                         actual_kopecks=actual, difference_kopecks=planned - actual, status=status))
    return {"rows": rows}


def read_csv(data):
    for encoding in ("utf-8-sig", "cp1251"):
        try:
            document = data.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    else:
        raise Invalid("Сохраните CSV в кодировке UTF-8 или Windows-1251.")
    if "\x00" in document:
        raise Invalid("Проверьте кодировку CSV — UTF-8 или Windows-1251.")
    # Pick the delimiter using only the header, so decimal commas in amounts are harmless.
    header = next((line for line in document.splitlines() if line.strip()), "")
    try:
        dialect = csv.Sniffer().sniff(header, delimiters=";,\t")
    except csv.Error:
        raise Invalid("CSV должен включать заголовки и разделитель — точку с запятой, запятую или табуляцию.")
    reader = csv.reader(io.StringIO(document, newline=""), dialect, strict=True)
    for cells in reader:
        yield reader.line_num, cells


def parse_xml(archive, name):
    data = archive.read(name)
    if b"\0" in data or b"<!DOCTYPE" in data:
        raise Invalid("Сохраните книгу как стандартный XLSX с XML в UTF-8.")
    return ET.fromstring(data)


def string_text(node):
    if node is None:
        return ""
    return "".join(text.text or "" for text in [*node.findall("{*}t"), *node.findall("{*}r/{*}t")])


def read_xlsx(data):
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        members = archive.infolist()
        if (len(members) > 512 or len(set(archive.namelist())) != len(members)
                or sum(m.file_size for m in members) > 12 * 1024 * 1024):
            raise Invalid("Книга слишком велика или содержит неоднозначные записи. Сохраните один лист с реестром.")
        workbook = parse_xml(archive, "xl/workbook.xml")
        links = parse_xml(archive, "xl/_rels/workbook.xml.rels")
        sheet = workbook.find("{*}sheets/{*}sheet")
        if sheet is None:
            raise Invalid("В книге не найден лист с реестром.")
        sheet_id = next((v for k, v in sheet.attrib.items() if k.endswith("}id")), None)
        targets = {}
        for link in links:
            if link.get("TargetMode") == "External":
                continue
            target = link.get("Target", "")
            path = posixpath.normpath(target.lstrip("/") if target.startswith("/") else posixpath.join("xl", target))
            if path.startswith("xl/"):
                targets[link.get("Id")] = (link.get("Type", "").rsplit("/", 1)[-1], path)
        kind, path = targets.get(sheet_id, ("", ""))
        if kind != "worksheet":
            raise Invalid("Первым листом книги должна быть таблица с реестром.")
        string_path = next((p for t, p in targets.values() if t == "sharedStrings"), "xl/sharedStrings.xml")
        strings = []
        if string_path in archive.namelist():
            strings = [string_text(item) for item in parse_xml(archive, string_path).findall("{*}si")]
        worksheet = parse_xml(archive, path)
        for index, row in enumerate(worksheet.iterfind("{*}sheetData/{*}row"), 1):
            values = []
            number = row.get("r", str(index))
            for cell in row.iterfind("{*}c"):
                raw_ref = cell.get("r")
                column = len(values)
                if raw_ref:
                    ref = re.fullmatch(r"([A-Z]{1,3})[1-9][0-9]{0,6}", raw_ref)
                    if not ref:
                        raise Invalid(f"Строка {number}. Некорректный адрес ячейки.")
                    column = 0
                    for letter in ref[1]:
                        column = column * 26 + ord(letter) - 64
                    column -= 1
                if column >= MAX_COLUMNS or column < len(values):
                    raise Invalid(f"Строка {number}. Проверьте порядок и количество столбцов.")
                kind = cell.get("t", "n")
                value = cell.findtext("{*}v", "")
                if kind == "s":
                    if not value.isascii() or not value.isdigit() or len(value) > 8 or int(value) >= len(strings):
                        raise Invalid(f"Строка {number}. Некорректная ссылка на общие строки.")
                    value = strings[int(value)]
                elif kind == "inlineStr":
                    value = string_text(cell.find("{*}is"))
                if cell.find("{*}f") is not None or kind not in {"s", "inlineStr", "n", "str"}:
                    value = None  # Report unsupported cells only when used in the register.
                values.extend([""] * (column - len(values)))
                values.append(value)
            yield number, values


def import_register(data, kind):
    spreadsheet = read_csv(data) if kind == "csv" else read_xlsx(data)
    columns = {}
    def records():
        for number, cells in spreadsheet:
            if all(isinstance(value, str) and not value.strip() for value in cells):
                continue
            if len(cells) > MAX_COLUMNS:
                raise Invalid(f"Строка {number}. Слишком много столбцов.")
            if not columns:
                for index, title in enumerate(cells):
                    heading = " ".join((title or "").casefold().split())
                    for field, names in HEADERS.items():
                        if heading in names:
                            if field in columns:
                                raise Invalid(f"Строка {number}. Заголовок «{title}» повторяется.")
                            columns[field] = index
                if columns.keys() != HEADERS.keys():
                    raise Invalid("В первой строке нужны заголовки «Контрагент», «Документ» и «Сумма».")
                continue
            item = {key: cells[i] if i < len(cells) else "" for key, i in columns.items()}
            if None in item.values():
                raise Invalid(f"Строка {number}. Замените формулы и специальные типы ячеек значениями.")
            yield number, item
        if not columns:
            raise Invalid("Пустой файл. Добавьте строку с заголовками.")
    try:
        result = validated(records(), "Реестр")
    except (csv.Error, ET.ParseError, zipfile.BadZipFile, KeyError, RuntimeError,
            LookupError, OSError, EOFError, zlib.error, NotImplementedError) as exc:
        raise Invalid("Не удалось прочитать файл. Проверьте формат и сохраните реестр ещё раз.") from exc
    return {"rows": [dict(party=p, document=d, amount=amount_text(a)) for p, d, a in result.values()]}


def demo():
    def records(items):
        return [dict(party=p, document=d, amount=a) for p, d, a in items]
    common = ("ООО «Меридиан»", "УПД-0410", "18500.00")
    return {
        "expected": records([("ООО «Север»", "УПД-0148", "48000.00"), ("АО «Линия»", "АКТ-0032", "72650.90"),
                             common, ("ООО «Север»", "АКТ-0017", "12450.00")]),
        "received": records([("ООО «Север»", "УПД-0148", "45000.00"), ("АО «Линия»", "АКТ-0032", "72650.90"), common,
                             ("ИП Морозов", "УПД-0124", "6900.00")]),
    }


def export_traces(endpoint, pending):
    transport = build_opener(ProxyHandler({}))
    last_warning = float("-inf")
    while True:
        spans = pending.get()
        record = {"resourceSpans": [{
            "resource": {"attributes": [{"key": "service.name", "value": {"stringValue": "missing-documents"}}]},
            "scopeSpans": [{"scope": {"name": "missing-documents.http"}, "spans": spans}],
        }]}
        try:
            request = Request(endpoint, json.dumps(record).encode(), {"Content-Type": "application/json"})
            with transport.open(request, timeout=2) as response:
                response.read(256)
        except OSError:
            # The request already completed. Do not retain data or block the application.
            if monotonic() - last_warning >= 60:
                print('{"event":"trace_export_failed"}', flush=True)
                last_warning = monotonic()


class Handler(BaseHTTPRequestHandler):
    log_routes = frozenset({"/", "/health", "/api/demo", "/api/import/csv", "/api/import/xlsx", "/api/reconcile"})

    def handle_one_request(self):
        started = monotonic()
        started_ns = time_ns()
        self.response_status = None
        self.operation = None
        try:
            super().handle_one_request()
        finally:
            if self.response_status is not None:
                # Only allowlisted identifiers can enter the access log.
                route = getattr(self, "path", "").partition("?")[0]
                method = getattr(self, "command", "")
                entry = {
                    "event": "http_request",
                    "method": method if method in {"GET", "POST"} else "OTHER",
                    "route": route if route in self.log_routes else "unknown",
                    "status": self.response_status,
                    "duration_ms": round((monotonic() - started) * 1000, 2),
                }
                pending = getattr(self.server, "trace_queue", None)
                if pending is not None and entry["route"] not in {"/health", "unknown"}:
                    trace_id = token_hex(16)
                    root = {"traceId": trace_id, "spanId": token_hex(8),
                            "name": f'{entry["method"]} {entry["route"]}', "kind": 2,
                            "startTimeUnixNano": str(started_ns), "endTimeUnixNano": str(time_ns()),
                            "status": {"code": 2 if self.response_status >= 500 else 0},
                            "attributes": [
                                {"key": "http.request.method", "value": {"stringValue": entry["method"]}},
                                {"key": "http.route", "value": {"stringValue": entry["route"]}},
                                {"key": "http.response.status_code", "value": {"intValue": str(self.response_status)}},
                            ]}
                    spans = [root]
                    if self.operation:
                        spans.append({**self.operation, "traceId": trace_id, "spanId": token_hex(8),
                                      "parentSpanId": root["spanId"], "kind": 1})
                    try:
                        pending.put_nowait(spans)
                        entry["trace_id"] = trace_id
                    except Full:
                        pass
                print(json.dumps(entry), flush=True)

    def log_request(self, code="-", size="-"):
        self.response_status = int(code)

    def log_message(self, fmt, *args):
        pass  # The standard formatter includes raw request lines and error text.

    def send_data(self, status, data, media="application/json; charset=utf-8"):
        if isinstance(data, dict):
            data = json.dumps(data, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", media)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; connect-src 'self'; base-uri 'none'; form-action 'none'")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        path = urlsplit(self.path).path
        if path == "/":
            self.send_data(200, Path(__file__).with_name("index.html").read_bytes(), "text/html; charset=utf-8")
        elif path == "/health":
            self.send_data(200, {"status": "ok"})
        elif path == "/api/demo":
            self.send_data(200, demo())
        else:
            self.send_data(404, {"error": "Страница не найдена."})

    def do_POST(self):
        path = urlsplit(self.path).path
        if path not in {"/api/import/csv", "/api/import/xlsx", "/api/reconcile"}:
            return self.send_data(404, {"error": "Адрес не найден."})
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if size < 1:
                raise Invalid("Запрос пуст.")
            if size > MAX_BODY:
                return self.send_data(413, {"error": "Максимальный размер запроса — 1 МиБ. Сократите реестры."})
            body = self.rfile.read(size)
            self.operation = {"name": {"/api/reconcile": "reconcile", "/api/import/csv": "import.csv",
                                       "/api/import/xlsx": "import.xlsx"}[path],
                              "startTimeUnixNano": str(time_ns())}
            try:
                if path == "/api/reconcile":
                    result = reconcile(json.loads(body))
                else:
                    result = import_register(body, path.rsplit("/", 1)[-1])
            finally:
                self.operation["endTimeUnixNano"] = str(time_ns())
        except Invalid as exc:
            return self.send_data(400, {"error": str(exc)})
        except (ValueError, RecursionError, UnicodeError):
            return self.send_data(400, {"error": "Не удалось прочитать запрос. Проверьте его формат."})
        self.send_data(200, result)


if __name__ == "__main__":
    server = ThreadingHTTPServer(("0.0.0.0", 8080), Handler)
    if os.environ.get("APP_ENVIRONMENT") == "development":
        endpoint = os.environ.get("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT",
                                  "http://opentelemetry-collector.openchoreo-observability-plane.svc.cluster.local.:4318/v1/traces")
        if endpoint:
            server.trace_queue = Queue(maxsize=64)
            Thread(target=export_traces, args=(endpoint, server.trace_queue), daemon=True).start()
    server.serve_forever()
