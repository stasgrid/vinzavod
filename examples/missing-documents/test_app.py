"""Public HTTP contracts and regression cases for the two-register workflow."""
import http.client
import io
import json
from pathlib import Path
import threading
import unittest
from zipfile import ZipFile

from http.server import ThreadingHTTPServer

BASE = Path(__file__).parent

def row(party, document, amount):
    return {"party": party, "document": document, "amount": amount}


def xlsx():
    ns = 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'
    rel = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships'
    pkg = 'http://schemas.openxmlformats.org/package/2006/relationships'
    buf = io.BytesIO()
    with ZipFile(buf, "w") as archive:
        archive.writestr('xl/workbook.xml', f'<workbook xmlns="{ns}" xmlns:r="{rel}"><sheets><sheet name="Реестр" r:id="rId3"/></sheets></workbook>')
        archive.writestr('xl/_rels/workbook.xml.rels', f'<Relationships xmlns="{pkg}"><Relationship Id="rId3" Type="{rel}/worksheet" Target="/xl/worksheets/sheet3.xml"/></Relationships>')
        archive.writestr('xl/sharedStrings.xml', f'<sst xmlns="{ns}"><si><r><t>Контр</t></r><r><t>агент</t></r></si></sst>')
        archive.writestr('xl/worksheets/sheet3.xml', f'''<worksheet xmlns="{ns}"><sheetData>
          <row r="2"><c r="B2" t="s"><v>0</v></c><c r="D2" t="inlineStr"><is><t>Документ</t></is></c><c r="E2" t="inlineStr"><is><t>Сумма</t></is></c></row>
          <row r="5"><c r="B5" t="inlineStr"><is><t>Астра</t></is></c><c r="D5" t="inlineStr"><is><t>001</t></is></c><c r="E5"><v>99.10</v></c></row>
        </sheetData></worksheet>''')
    return buf.getvalue()


class Contracts(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not (BASE / "app.py").exists():
            raise AssertionError("Сервис сверки отсутствует")
        from app import Handler
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def request(self, method, path, body=None, media="application/json"):
        conn = http.client.HTTPConnection(*self.server.server_address, timeout=4)
        try:
            try:
                conn.request(method, path, body, {"Content-Type": media})
            except BrokenPipeError:
                # The server may finish sending its 413 before the upload completes.
                pass
            res = conn.getresponse()
            data = res.read()
            return res.status, json.loads(data) if res.getheader("Content-Type").startswith("application/json") else data
        finally:
            conn.close()

    def reconcile(self, expected, received):
        return self.request("POST", "/api/reconcile", json.dumps(dict(expected=expected, received=received)).encode())

    def test_exact_kopecks_status_and_composite_key(self):
        expected = [row(" АСТРА ", "001", "10 000,10"), row("Юг", "001", "0"), row("Астра", "A-2", "-2.56")]
        received = [row("Астра", "001", "10000.11"), row("Астра", "a-2", "-2,56"), row("Порт", "001", "8")]
        code, result = self.reconcile(expected, received)
        self.assertEqual(code, 200)
        self.assertEqual([(r["expected_kopecks"], r["actual_kopecks"], r["difference_kopecks"], r["status"])
                          for r in result["rows"]], [(1000010, 1000011, -1, "difference"), (0, 0, 0, "missing"), (-256, -256, 0, "received"), (0, 800, -800, "unexpected")])
        self.assertEqual(self.reconcile(expected, expected)[1]["rows"][0]["status"], "received")

    def test_demo_reproduces_acceptance_example(self):
        code, data = self.request("GET", "/api/demo")
        self.assertEqual(code, 200)
        result = self.reconcile(data["expected"], data["received"])[1]
        example = next(r for r in result["rows"] if r["document"] == "УПД-0148")
        self.assertEqual((example["expected_kopecks"], example["actual_kopecks"],
                          example["difference_kopecks"], example["status"]),
                         (4800000, 4500000, 300000, "difference"))

    def test_duplicates_and_malformed_money_are_actionable(self):
        a = row("Астра", "001", "1")
        for expected in ([a, dict(a, party=" астра ")], [dict(a, amount="12.345")], [dict(a, amount="1 2")],
                         [dict(a, amount="1e9")], [dict(a, amount=True)], [dict(a, document=" ")]):
            with self.subTest(expected=expected):
                code, result = self.reconcile(expected, [])
                self.assertEqual(code, 400)
                self.assertIn("строка", result["error"].lower())

    def test_import_cp1251_with_quotes_and_reordered_columns(self):
        csv = 'Сумма;Номер документа;Контрагент\r\n"1 000,30";0001;"ООО А; Б"\r\n'
        code, data = self.request("POST", "/api/import/csv", csv.encode('cp1251'), "application/octet-stream")
        self.assertEqual(code, 200)
        self.assertEqual(data["rows"], [row("ООО А; Б", "0001", "1000.30")])

    def test_first_sheet_relationship_shared_strings_and_sparse_columns(self):
        code, data = self.request("POST", "/api/import/xlsx", xlsx(), "application/octet-stream")
        self.assertEqual(code, 200)
        self.assertEqual(data["rows"], [row("Астра", "001", "99.10")])

    def test_invalid_uploads_rejected(self):
        for kind, body in [('csv', b'party,document,amount\nA,B,1\nA,B,2\n'), ('xlsx', b'not a spreadsheet'), ('csv', b'fake,title\na,1')]:
            code, data = self.request("POST", "/api/import/" + kind, body, "application/octet-stream")
            self.assertEqual(code, 400)
            self.assertTrue(data["error"])

    def test_enforces_factory_request_limit(self):
        code, result = self.request("POST", "/api/import/csv", b"x" * (1024 * 1024 + 1), "application/octet-stream")
        self.assertEqual(code, 413)
        self.assertIn("1 М", result["error"])

    def test_vendor_group_key_is_shared_across_registers(self):
        expected = [row("Straße", "1", "3"), row("STRASSE", "2", "1")]
        rows = self.reconcile(expected, [])[1]["rows"]
        self.assertEqual(rows[0]["party_key"], rows[1]["party_key"])

    def test_root_health_and_demo(self):
        self.assertEqual(self.request("GET", "/health")[0], 200)
        code, body = self.request("GET", "/")
        self.assertEqual(code, 200)
        self.assertIn("Недостающие документы", body.decode())
        code, demo = self.request("GET", "/api/demo")
        self.assertEqual(code, 200)
        statuses = {r["status"] for r in self.reconcile(demo["expected"], demo["received"])[1]["rows"]}
        self.assertEqual(statuses, {"missing", "received", "difference", "unexpected"})

    def test_request_logs_only_contain_allowlisted_operation_fields(self):
        from app import Handler
        from contextlib import redirect_stderr, redirect_stdout
        from http.server import HTTPServer
        with HTTPServer(("127.0.0.1", 0), Handler) as server:
            for method, path, body, route, status in (
                ("POST", "/api/reconcile?party=private-party", b'{"doc":"private-document"}', "/api/reconcile", 400),
                ("GET", "/private-account", None, "unknown", 404),
                ("PRIVATE-METHOD", "/health", None, "/health", 501),
            ):
                with self.subTest(method=method):
                    out, err = io.StringIO(), io.StringIO()
                    with redirect_stdout(out), redirect_stderr(err):
                        worker = threading.Thread(target=server.handle_request)
                        worker.start()
                        conn = http.client.HTTPConnection(*server.server_address, timeout=4)
                        try:
                            conn.request(method, path, body)
                            response = conn.getresponse()
                            self.assertEqual(response.status, status)
                            response.read()
                        finally:
                            conn.close()
                            worker.join(timeout=4)
                    self.assertFalse(worker.is_alive())
                    self.assertEqual(err.getvalue(), "")
                    entry = json.loads(out.getvalue())
                    duration = entry.pop("duration_ms")
                    self.assertIsInstance(duration, (int, float))
                    self.assertGreaterEqual(duration, 0)
                    self.assertEqual(entry, dict(event="http_request", method=method if method in {"GET", "POST"} else "OTHER",
                                                 route=route, status=status))

    def test_trace_records_actual_operation_without_register_or_query_data(self):
        import queue
        spans = self.server.trace_queue = queue.Queue(8)
        try:
            self.request("GET", "/health")
            self.assertTrue(spans.empty())
            payload = dict(expected=[row("private-party", "private-doc", "9")], received=[])
            status, data = self.request("POST", "/api/reconcile?private-query",
                                        json.dumps(payload).encode())
            self.assertEqual(status, 200)
            self.assertEqual(data["rows"][0]["difference_kopecks"], 900)
            recorded = spans.get(timeout=1)
            raw = json.dumps(recorded)
            self.assertNotIn("private", raw)
            root, operation = recorded
            self.assertEqual(root["name"], "POST /api/reconcile")
            self.assertEqual(operation["name"], "reconcile")
            self.assertEqual(operation["traceId"], root["traceId"])
            self.assertEqual(operation["parentSpanId"], root["spanId"])
            self.assertLessEqual(int(root["startTimeUnixNano"]), int(operation["startTimeUnixNano"]))
            self.assertLessEqual(int(operation["endTimeUnixNano"]), int(root["endTimeUnixNano"]))
        finally:
            del self.server.trace_queue
