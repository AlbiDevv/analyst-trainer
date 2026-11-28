from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Any, Iterable

from src.fact_graph import FactGraphController, FactNode


class HitPolicy(str, Enum):
    UNIQUE = "UNIQUE"
    PRIORITY = "PRIORITY"


DISCOUNT_OPS = ("ANY", "<", "<=", ">", ">=", "==")
MARGIN_OPS = ("ANY", "<", "<=", ">", ">=", "==", "IS_NULL", "NOT_NULL")


def _matches_numeric(value: float, op: str, target: float | None) -> bool:
    if op == "ANY":
        return True
    if target is None:
        raise ValueError(f"Numeric operator '{op}' requires a threshold value")
    if op == "<":
        return value < target
    if op == "<=":
        return value <= target
    if op == ">":
        return value > target
    if op == ">=":
        return value >= target
    if op == "==":
        return value == target
    raise ValueError(f"Unsupported numeric operator: {op}")


@dataclass(frozen=True)
class DecisionRule:
    """Single row of a formal DMN-subset decision table."""

    rule_id: str
    priority: int
    discount_op: str
    discount_val: float | None
    margin_op: str
    margin_val: float | None
    verdict: int | str  # 1 (auto), 0 (escalate), or "CLARIFY"

    def __post_init__(self) -> None:
        if self.discount_op not in DISCOUNT_OPS:
            raise ValueError(f"Unsupported discount_op: {self.discount_op}")
        if self.margin_op not in MARGIN_OPS:
            raise ValueError(f"Unsupported margin_op: {self.margin_op}")
        if self.discount_op != "ANY" and self.discount_val is None:
            raise ValueError(f"Rule {self.rule_id}: discount_val required for '{self.discount_op}'")
        if self.margin_op not in ("ANY", "IS_NULL", "NOT_NULL") and self.margin_val is None:
            raise ValueError(f"Rule {self.rule_id}: margin_val required for '{self.margin_op}'")

    def matches(self, discount: float, margin: float | None) -> bool:
        if not _matches_numeric(discount, self.discount_op, self.discount_val):
            return False
        if self.margin_op == "IS_NULL":
            return margin is None
        if self.margin_op == "NOT_NULL":
            return margin is not None
        if self.margin_op == "ANY":
            return True
        if margin is None:
            return False
        return _matches_numeric(margin, self.margin_op, self.margin_val)


@dataclass(frozen=True)
class StaticAnalysisIssue:
    kind: str  # "GAP" | "CONFLICT" | "GAP_NULL"
    sample_discount: float
    sample_margin: float | None
    region_desc: str
    matched_rule_ids: tuple[str, ...]
    message: str


@dataclass(frozen=True)
class TraceabilityFailure:
    test_id: str
    discount: float
    margin: float | None
    expected: int | str
    actual: int | str
    note: str
    related_facts: tuple[str, ...]
    missed_in_interview: tuple[FactNode, ...]
    matched_rule_ids: tuple[str, ...] = ()


@dataclass
class VerificationReport:
    hit_policy: HitPolicy
    total_tests: int
    passed_tests: int
    static_issues: list[StaticAnalysisIssue]
    failures: list[TraceabilityFailure]

    @property
    def is_valid(self) -> bool:
        has_gaps = any(i.kind in ("GAP", "GAP_NULL") for i in self.static_issues)
        has_conflicts = (
            self.hit_policy == HitPolicy.UNIQUE
            and any(i.kind == "CONFLICT" for i in self.static_issues)
        )
        return not has_gaps and not has_conflicts and self.passed_tests == self.total_tests

    def to_dict(self) -> dict[str, Any]:
        return {
            "is_valid": self.is_valid,
            "hit_policy": self.hit_policy.value,
            "total_tests": self.total_tests,
            "passed_tests": self.passed_tests,
            "static_issues": [
                {
                    "kind": i.kind,
                    "sample_discount": i.sample_discount,
                    "sample_margin": i.sample_margin,
                    "region_desc": i.region_desc,
                    "matched_rule_ids": list(i.matched_rule_ids),
                    "message": i.message,
                }
                for i in self.static_issues
            ],
            "failures": [
                {
                    "test_id": f.test_id,
                    "discount": f.discount,
                    "margin": f.margin,
                    "expected": f.expected,
                    "actual": f.actual,
                    "note": f.note,
                    "matched_rule_ids": list(f.matched_rule_ids),
                    "missed_in_interview": [
                        {"fact_id": n.fact_id, "intent": n.intent}
                        for n in f.missed_in_interview
                    ],
                }
                for f in self.failures
            ],
        }


@dataclass(frozen=True)
class _AxisCell:
    lo: float
    hi: float
    lo_inc: bool
    hi_inc: bool
    sample: float

    def fmt(self) -> str:
        if self.lo == self.hi and self.lo_inc and self.hi_inc:
            return f"{{{self.lo:g}}}"
        lb = "[" if self.lo_inc else "("
        rb = "]" if self.hi_inc else ")"
        return f"{lb}{self.lo:g}, {self.hi:g}{rb}"


def _build_axis_partition(bounds: tuple[float, float], thresholds: list[float]) -> list[_AxisCell]:
    pts = sorted({bounds[0], bounds[1], *(t for t in thresholds if bounds[0] <= t <= bounds[1])})
    cells: list[_AxisCell] = []
    for idx, p in enumerate(pts):
        cells.append(_AxisCell(p, p, True, True, p))
        if idx + 1 < len(pts):
            nxt = pts[idx + 1]
            cells.append(_AxisCell(p, nxt, False, False, (p + nxt) / 2.0))
    return cells


class DecisionTable:
    """Deterministic DMN-subset rule interpreter and exact symbolic domain analyzer."""

    def __init__(
        self,
        rules: list[DecisionRule],
        hit_policy: HitPolicy = HitPolicy.PRIORITY,
    ) -> None:
        self.rules = sorted(rules, key=lambda r: r.priority)
        self.hit_policy = hit_policy

    @classmethod
    def from_raw_rules(
        cls,
        raw_rules: Iterable[dict[str, Any]],
        hit_policy: HitPolicy | str = HitPolicy.PRIORITY,
    ) -> "DecisionTable":
        policy = HitPolicy(hit_policy) if isinstance(hit_policy, str) else hit_policy
        rules = [
            DecisionRule(
                rule_id=str(r["rule_id"]).strip(),
                priority=int(r["priority"]),
                discount_op=str(r["discount_op"]).strip(),
                discount_val=float(r["discount_val"]) if r.get("discount_val") not in (None, "") else None,
                margin_op=str(r["margin_op"]).strip(),
                margin_val=float(r["margin_val"]) if r.get("margin_val") not in (None, "") else None,
                verdict=int(r["verdict"]) if str(r["verdict"]) in ("0", "1") else str(r["verdict"]),
            )
            for r in raw_rules
        ]
        return cls(rules=rules, hit_policy=policy)

    def evaluate(self, discount: float, margin: float | None) -> tuple[int | str, list[DecisionRule]]:
        """Execute rules deterministically without hardcoding domain logic."""
        matched = [r for r in self.rules if r.matches(discount, margin)]
        if not matched:
            return "UNCOVERED", []
        if self.hit_policy == HitPolicy.UNIQUE and len(matched) > 1:
            verdicts = {m.verdict for m in matched}
            if len(verdicts) > 1:
                return "AMBIGUOUS", matched
        return matched[0].verdict, matched

    def analyze_domain(
        self,
        discount_bounds: tuple[float, float] = (0.0, 100.0),
        margin_bounds: tuple[float, float] = (0.0, 100.0),
    ) -> list[StaticAnalysisIssue]:
        """Exact critical-point decomposition across numeric domain AND missing-margin (NULL) domain."""
        d_cells = _build_axis_partition(
            discount_bounds, [r.discount_val for r in self.rules if r.discount_val is not None]
        )
        m_cells = _build_axis_partition(
            margin_bounds, [r.margin_val for r in self.rules if r.margin_val is not None]
        )

        # Group uncovered / conflicting elementary cells by signature
        grouped: dict[tuple[str, tuple[str, ...]], list[tuple[_AxisCell, _AxisCell | None]]] = {}

        for dc in d_cells:
            for mc in m_cells:
                matched = [r for r in self.rules if r.matches(dc.sample, mc.sample)]
                if not matched:
                    grouped.setdefault(("GAP", ()), []).append((dc, mc))
                elif self.hit_policy == HitPolicy.UNIQUE and len(matched) > 1 and len({r.verdict for r in matched}) > 1:
                    ids = tuple(r.rule_id for r in matched)
                    grouped.setdefault(("CONFLICT", ids), []).append((dc, mc))

            # Check missing margin (margin = None)
            null_matched = [r for r in self.rules if r.matches(dc.sample, None)]
            if not null_matched:
                grouped.setdefault(("GAP_NULL", ()), []).append((dc, None))
            elif self.hit_policy == HitPolicy.UNIQUE and len(null_matched) > 1 and len({r.verdict for r in null_matched}) > 1:
                ids = tuple(r.rule_id for r in null_matched)
                grouped.setdefault(("CONFLICT", ids), []).append((dc, None))

        issues: list[StaticAnalysisIssue] = []
        for (kind, ids), coords in grouped.items():
            d0, m0 = coords[0]
            d_min = min(dc.lo for dc, _ in coords)
            d_max = max(dc.hi for dc, _ in coords)
            d_span = f"скидка {d_min:g}%" if d_min == d_max else f"скидка {d_min:g}–{d_max:g}%"
            if m0 is None:
                region_desc = f"{d_span}, маржа не указана"
                sample_m = None
            else:
                m_non_null = [mc for _, mc in coords if mc is not None]
                m_min = min(mc.lo for mc in m_non_null)
                m_max = max(mc.hi for mc in m_non_null)
                m_span = f"маржа {m_min:g}%" if m_min == m_max else f"маржа {m_min:g}–{m_max:g}%"
                region_desc = f"{d_span}, {m_span}"
                sample_m = m0.sample

            if kind == "GAP":
                msg = f"Пробел в таблице: область ({region_desc}) не охвачена ни одним правилом."
            elif kind == "GAP_NULL":
                msg = f"Не задано действие при пустой марже ({d_span})."
            else:
                mode_note = (
                    "конфликт при проверке на уникальность правил"
                    if self.hit_policy == HitPolicy.UNIQUE
                    else "разрешается по приоритету строк"
                )
                msg = f"Пересечение нескольких правил ({len(ids)}) с разными решениями в области ({region_desc}; {mode_note})."

            issues.append(
                StaticAnalysisIssue(
                    kind=kind,
                    sample_discount=d0.sample,
                    sample_margin=sample_m,
                    region_desc=region_desc,
                    matched_rule_ids=ids,
                    message=msg,
                )
            )
        return issues

    def build_heatmap(self, d_max: int = 16, m_max: int = 24) -> list[dict[str, Any]]:
        """Generate integer-percent evaluation matrix for interactive 2D visualization."""
        cells: list[dict[str, Any]] = []
        for d in range(0, d_max + 1):
            for m in range(0, m_max + 1):
                verdict, matched = self.evaluate(float(d), float(m))
                conflict = len(matched) > 1 and len({r.verdict for r in matched}) > 1
                cells.append({
                    "d": d,
                    "m": m,
                    "verdict": verdict,
                    "conflict": conflict,
                })
        return cells


def verify_solution(
    table: DecisionTable,
    tests: list[dict[str, Any]],
    fact_graph: FactGraphController | None = None,
) -> VerificationReport:
    """Run static domain analysis, boundary tests, and counterexample-to-interview traceability."""
    static_issues = table.analyze_domain()
    failures: list[TraceabilityFailure] = []
    passed = 0

    for case in tests:
        d_val = float(case["discount"])
        m_val = float(case["margin"]) if case["margin"] is not None else None
        actual, matched = table.evaluate(d_val, m_val)
        expected = case["expected"]
        if actual == expected:
            passed += 1
            continue

        related = tuple(case.get("related_facts", []))
        missed: list[FactNode] = []
        if fact_graph is not None:
            for fid in related:
                if fid not in fact_graph.disclosed_ids and fid in fact_graph.nodes:
                    missed.append(fact_graph.nodes[fid])

        failures.append(
            TraceabilityFailure(
                test_id=case["test_id"],
                discount=d_val,
                margin=m_val,
                expected=expected,
                actual=actual,
                note=case.get("note", ""),
                related_facts=related,
                missed_in_interview=tuple(missed),
                matched_rule_ids=tuple(r.rule_id for r in matched),
            )
        )

    return VerificationReport(
        hit_policy=table.hit_policy,
        total_tests=len(tests),
        passed_tests=passed,
        static_issues=static_issues,
        failures=failures,
    )
