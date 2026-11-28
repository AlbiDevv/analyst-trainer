from __future__ import annotations

import argparse
import json
import mimetypes
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from src.decision_table import DecisionTable, HitPolicy, verify_solution
from src.fact_graph import FactGraphController, load_case

ROOT = Path(__file__).resolve().parent
CASE_PATH = ROOT / "cases" / "discount_approval_v1.json"
STATIC_DIR = ROOT / "static"


class AppState:
    """Состояние текущей учебной сессии и загруженного кейса."""

    def __init__(self, case_path: Path = CASE_PATH) -> None:
        self.case_data: dict[str, Any] = load_case(case_path)
        self.fact_graph: FactGraphController = FactGraphController.from_case_dict(self.case_data)

    def presets(self) -> dict[str, Any]:
        return {
            "buggy_lt10": {
                "label": "Ошибка: граница строго меньше 10%",
                "hit_policy": "PRIORITY",
                "rules": [
                    {"rule_id": "R0_NULL", "priority": 1, "discount_op": "ANY", "discount_val": None, "margin_op": "IS_NULL", "margin_val": None, "verdict": "CLARIFY"},
                    {"rule_id": "R1_STRICT", "priority": 2, "discount_op": "<", "discount_val": 10.0, "margin_op": ">=", "margin_val": 15.0, "verdict": 1},
                    {"rule_id": "R2_OTHER", "priority": 3, "discount_op": "ANY", "discount_val": None, "margin_op": "ANY", "margin_val": None, "verdict": 0},
                ],
            },
            "buggy_no_margin": {
                "label": "Ошибка: не учтена проверка маржи",
                "hit_policy": "PRIORITY",
                "rules": [
                    {"rule_id": "R0_NULL", "priority": 1, "discount_op": "ANY", "discount_val": None, "margin_op": "IS_NULL", "margin_val": None, "verdict": "CLARIFY"},
                    {"rule_id": "R1_NO_MARG", "priority": 2, "discount_op": "<=", "discount_val": 10.0, "margin_op": "ANY", "margin_val": None, "verdict": 1},
                    {"rule_id": "R2_OTHER", "priority": 3, "discount_op": "ANY", "discount_val": None, "margin_op": "ANY", "margin_val": None, "verdict": 0},
                ],
            },
            "buggy_gap_at_10": {
                "label": "Ошибка: пропущена скидка ровно 10%",
                "hit_policy": "PRIORITY",
                "rules": [
                    {"rule_id": "R0_NULL", "priority": 1, "discount_op": "ANY", "discount_val": None, "margin_op": "IS_NULL", "margin_val": None, "verdict": "CLARIFY"},
                    {"rule_id": "R1_LT10", "priority": 2, "discount_op": "<", "discount_val": 10.0, "margin_op": ">=", "margin_val": 15.0, "verdict": 1},
                    {"rule_id": "R2_LOW_M", "priority": 3, "discount_op": "ANY", "discount_val": None, "margin_op": "<", "margin_val": 15.0, "verdict": 0},
                    {"rule_id": "R3_GT10", "priority": 4, "discount_op": ">", "discount_val": 10.0, "margin_op": ">=", "margin_val": 15.0, "verdict": 0},
                ],
            },
            "reference_v1": {
                "label": "Эталон: основной регламент",
                "hit_policy": "PRIORITY",
                "rules": self.case_data["reference_rules_v1"],
            },
            "reference_cr_v2": {
                "label": "Эталон: новые условия (лимит 7%)",
                "hit_policy": "PRIORITY",
                "rules": self.case_data["reference_rules_cr_v2"],
            },
        }


def make_handler(state: AppState) -> type[BaseHTTPRequestHandler]:
    class VerifierRequestHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return  # Keep server output clean

        def _send_json(self, payload: dict[str, Any], status: HTTPStatus = HTTPStatus.OK) -> None:
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _read_json(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length", "0"))
            body = self.rfile.read(length) if length > 0 else b"{}"
            return json.loads(body.decode("utf-8"))

        def do_GET(self) -> None:  # noqa: N802
            path = self.path.split("?", 1)[0]
            if path == "/api/state":
                self._send_json({
                    "case_id": state.case_data["case_id"],
                    "title": state.case_data["title"],
                    "description": state.case_data["description"],
                    "fact_graph": state.fact_graph.public_state(),
                    "presets": state.presets(),
                    "test_suites": {
                        "v1": state.case_data["boundary_tests_v1"],
                        "cr_v2": state.case_data["change_request_tests_v2"],
                    },
                })
                return

            if path in ("/", "/index.html"):
                target = STATIC_DIR / "index.html"
            else:
                rel = path.lstrip("/")
                target = (STATIC_DIR / rel).resolve()
                if not str(target).startswith(str(STATIC_DIR.resolve())):
                    self.send_error(HTTPStatus.FORBIDDEN)
                    return

            if not target.is_file():
                self.send_error(HTTPStatus.NOT_FOUND)
                return

            mime, _ = mimetypes.guess_type(str(target))
            data = target.read_bytes()
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", f"{mime or 'application/octet-stream'}; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_POST(self) -> None:  # noqa: N802
            path = self.path.split("?", 1)[0]
            try:
                payload = self._read_json()
            except Exception as exc:
                self._send_json({"error": f"Invalid JSON: {exc}"}, HTTPStatus.BAD_REQUEST)
                return

            if path == "/api/chat":
                question = str(payload.get("question", ""))
                turn = state.fact_graph.ask(question)
                self._send_json({
                    "turn": {
                        "matched_fact_id": turn.matched_fact_id,
                        "disclosed": turn.disclosed,
                        "reply": turn.reply,
                        "blocked_reason": turn.blocked_reason,
                        "newly_revealed_params": list(turn.newly_revealed_params),
                    },
                    "fact_graph": state.fact_graph.public_state(),
                })
                return

            if path == "/api/change-request":
                state.fact_graph.activate_change_request()
                self._send_json({"fact_graph": state.fact_graph.public_state()})
                return

            if path == "/api/reset":
                state.fact_graph.reset()
                self._send_json({"fact_graph": state.fact_graph.public_state()})
                return

            if path == "/api/verify":
                try:
                    raw_rules = payload.get("rules", [])
                    hit_policy = HitPolicy(payload.get("hit_policy", "PRIORITY"))
                    suite_key = payload.get("test_suite", "v1")
                    tests = (
                        state.case_data["change_request_tests_v2"]
                        if suite_key == "cr_v2"
                        else state.case_data["boundary_tests_v1"]
                    )
                    table = DecisionTable.from_raw_rules(raw_rules, hit_policy=hit_policy)
                    report = verify_solution(table, tests, state.fact_graph)
                    heatmap = table.build_heatmap(d_max=16, m_max=24)

                    test_outcomes = []
                    for tc in tests:
                        d_v = float(tc["discount"])
                        m_v = float(tc["margin"]) if tc["margin"] is not None else None
                        actual, matched = table.evaluate(d_v, m_v)
                        test_outcomes.append({
                            "test_id": tc["test_id"],
                            "title": tc.get("title", tc["note"]),
                            "discount": d_v,
                            "margin": m_v,
                            "expected": tc["expected"],
                            "actual": actual,
                            "passed": actual == tc["expected"],
                            "note": tc["note"],
                            "matched_rule_ids": [r.rule_id for r in matched],
                        })

                    self._send_json({
                        "report": report.to_dict(),
                        "test_suite": suite_key,
                        "test_outcomes": test_outcomes,
                        "heatmap": heatmap,
                    })
                except Exception as exc:
                    self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
                return

            self.send_error(HTTPStatus.NOT_FOUND)

    return VerifierRequestHandler


def create_server(host: str = "127.0.0.1", port: int = 8080) -> ThreadingHTTPServer:
    state = AppState()
    return ThreadingHTTPServer((host, port), make_handler(state))


def main() -> None:
    parser = argparse.ArgumentParser(description="Тренажёр системного и бизнес-аналитика — веб-сервер")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8080)
    args = parser.parse_args()

    srv = create_server(args.host, args.port)
    print(f"Тренажёр «Виртуальный заказчик» запущен: http://{args.host}:{args.port}")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nСервер остановлен.")
    finally:
        srv.server_close()


if __name__ == "__main__":
    main()
