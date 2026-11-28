import json
import sys
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from web_app import create_server


class WebApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.server = create_server("127.0.0.1", 0)
        cls.port = cls.server.server_port
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()

    def _req(self, path: str, method: str = "GET", payload: dict | None = None) -> tuple[int, dict]:
        url = f"http://127.0.0.1:{self.port}{path}"
        data = None if payload is None else json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(url, data=data, method=method, headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))

    def test_index_html_served(self) -> None:
        url = f"http://127.0.0.1:{self.port}/"
        with urllib.request.urlopen(url, timeout=5) as resp:
            html = resp.read().decode("utf-8")
            self.assertEqual(resp.status, 200)
            self.assertIn("Виртуальный заказчик", html)

    def test_state_chat_and_verify_flow(self) -> None:
        code, st = self._req("/api/state")
        self.assertEqual(code, 200)
        self.assertIn("buggy_lt10", st["presets"])

        # Reset and ask general + margin question
        self._req("/api/reset", "POST", {})
        c1, r1 = self._req("/api/chat", "POST", {"question": "Как работает правило согласования?"})
        self.assertEqual(c1, 200)
        self.assertTrue(r1["turn"]["disclosed"])

        # Verify buggy_lt10 preset detects T2 failure + traceability
        code_v, res_v = self._req(
            "/api/verify",
            "POST",
            {
                "rules": st["presets"]["buggy_lt10"]["rules"],
                "hit_policy": "PRIORITY",
                "test_suite": "v1",
            },
        )
        self.assertEqual(code_v, 200)
        self.assertEqual(res_v["report"]["passed_tests"], 5)
        self.assertEqual(res_v["report"]["failures"][0]["test_id"], "T2_both_boundaries")

        # Verify reference_v1 passes 6/6
        _, res_ok = self._req(
            "/api/verify",
            "POST",
            {
                "rules": st["presets"]["reference_v1"]["rules"],
                "hit_policy": "PRIORITY",
                "test_suite": "v1",
            },
        )
        self.assertTrue(res_ok["report"]["is_valid"])
        self.assertEqual(res_ok["report"]["passed_tests"], 6)


if __name__ == "__main__":
    unittest.main()
