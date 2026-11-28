from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class FactNode:
    """Single domain node inside the controlled interview fact graph."""

    fact_id: str
    intent: str
    keywords: tuple[str, ...]
    requires: tuple[str, ...]
    response: str
    revealed_params: tuple[str, ...]
    is_change_request: bool = False


@dataclass
class DialogTurnResult:
    """Structured result of one dialog turn against the FSM fact graph."""

    matched_fact_id: str | None
    disclosed: bool
    reply: str
    blocked_reason: str | None = None
    newly_revealed_params: tuple[str, ...] = ()


class FactGraphController:
    """Конечный автомат раскрытия скрытых фактов строго по регламенту кейса."""

    def __init__(self, nodes: list[FactNode]) -> None:
        self.nodes: dict[str, FactNode] = {n.fact_id: n for n in nodes}
        self.disclosed_ids: set[str] = set()
        self.change_request_active: bool = False
        self.history: list[dict[str, Any]] = []

    @classmethod
    def from_case_dict(cls, case_data: dict[str, Any]) -> "FactGraphController":
        nodes = [
            FactNode(
                fact_id=raw["fact_id"],
                intent=raw["intent"],
                keywords=tuple(k.lower() for k in raw["keywords"]),
                requires=tuple(raw.get("requires", [])),
                response=raw["response"],
                revealed_params=tuple(raw.get("revealed_params", [])),
                is_change_request=bool(raw.get("is_change_request", False)),
            )
            for raw in case_data["fact_graph"]
        ]
        return cls(nodes)

    def reset(self) -> None:
        """Reset interview state to initial locked graph."""
        self.disclosed_ids.clear()
        self.change_request_active = False
        self.history.clear()

    def activate_change_request(self) -> None:
        """Unlock Change Request branch after initial rule table submission."""
        self.change_request_active = True

    def ask(self, question: str) -> DialogTurnResult:
        """Match an analyst's question strictly to allowed FactGraph nodes without hallucination."""
        q_norm = " ".join(question.strip().lower().split())
        if not q_norm:
            return DialogTurnResult(
                matched_fact_id=None,
                disclosed=False,
                reply="Задайте вопрос заказчику.",
                blocked_reason="empty_question",
            )

        candidates: list[tuple[int, int, FactNode]] = []
        for node in self.nodes.values():
            if node.is_change_request and not self.change_request_active:
                continue
            hits = [len(kw) for kw in node.keywords if kw in q_norm]
            if hits:
                # Score = number of distinct matched cues * 100 + total matched stem length
                score = len(hits) * 100 + sum(hits)
                reqs_met = int(all(req in self.disclosed_ids for req in node.requires))
                is_new = int(node.fact_id not in self.disclosed_ids)
                candidates.append((score + reqs_met * 25 + is_new * 10, reqs_met, node))

        if not candidates:
            res = DialogTurnResult(
                matched_fact_id=None,
                disclosed=False,
                reply="На этот запрос в карте фактов заказчика нет регламентных сведений. Уточните бизнес-правило.",
                blocked_reason="no_fact_match",
            )
            self.history.append({"question": question, "reply": res.reply, "fact_id": None, "disclosed": False})
            return res

        candidates.sort(key=lambda item: (item[0], item[1]), reverse=True)
        chosen = candidates[0][2]

        missing_deps = [req for req in chosen.requires if req not in self.disclosed_ids]
        if missing_deps:
            dep_intents = [self.nodes[d].intent for d in missing_deps if d in self.nodes]
            res = DialogTurnResult(
                matched_fact_id=chosen.fact_id,
                disclosed=False,
                reply=f"Сначала уточните: {', '.join(dep_intents)}, затем переходите к частным деталям.",
                blocked_reason=f"missing_prerequisites:{','.join(missing_deps)}",
            )
            self.history.append({"question": question, "reply": res.reply, "fact_id": chosen.fact_id, "disclosed": False})
            return res

        is_new = chosen.fact_id not in self.disclosed_ids
        self.disclosed_ids.add(chosen.fact_id)
        res = DialogTurnResult(
            matched_fact_id=chosen.fact_id,
            disclosed=True,
            reply=chosen.response,
            newly_revealed_params=chosen.revealed_params if is_new else (),
        )
        self.history.append({"question": question, "reply": res.reply, "fact_id": chosen.fact_id, "disclosed": True})
        return res

    def undisclosed_facts(self, include_change_requests: bool = False) -> list[FactNode]:
        """Return hidden facts the analyst has not uncovered yet."""
        return [
            node
            for node in self.nodes.values()
            if node.fact_id not in self.disclosed_ids
            and (include_change_requests or not node.is_change_request)
        ]

    def public_state(self) -> dict[str, Any]:
        """Return UI-safe state without leaking hidden threshold responses before disclosure."""
        nodes_view = []
        for node in self.nodes.values():
            if node.is_change_request and not self.change_request_active:
                nodes_view.append({
                    "fact_id": node.fact_id,
                    "intent": "Изменение требований (этап CR пока не активирован)",
                    "disclosed": False,
                    "locked": True,
                    "params": [],
                })
            else:
                opened = node.fact_id in self.disclosed_ids
                nodes_view.append({
                    "fact_id": node.fact_id,
                    "intent": node.intent,
                    "disclosed": opened,
                    "locked": False,
                    "params": list(node.revealed_params) if opened else [],
                })
        return {
            "change_request_active": self.change_request_active,
            "disclosed_count": len(self.disclosed_ids),
            "total_visible_nodes": sum(1 for n in self.nodes.values() if not n.is_change_request or self.change_request_active),
            "nodes": nodes_view,
            "history": list(self.history),
        }


def load_case(path: str | Path) -> dict[str, Any]:
    with Path(path).open("r", encoding="utf-8") as fh:
        return json.load(fh)
