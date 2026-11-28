import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from src.decision_table import DecisionRule, DecisionTable, HitPolicy, verify_solution
from src.fact_graph import FactGraphController, load_case


class DecisionTableVerifierTests(unittest.TestCase):
    def setUp(self) -> None:
        self.case = load_case(ROOT / "cases" / "discount_approval_v1.json")

    def test_reference_table_passes_all_six_boundary_tests_and_has_no_gaps(self) -> None:
        table = DecisionTable.from_raw_rules(self.case["reference_rules_v1"], HitPolicy.PRIORITY)
        report = verify_solution(table, self.case["boundary_tests_v1"])
        self.assertEqual(report.passed_tests, 6)
        self.assertEqual(report.total_tests, 6)
        self.assertFalse(any(i.kind in ("GAP", "GAP_NULL") for i in report.static_issues))
        self.assertTrue(report.is_valid)

    def test_strict_less_than_ten_fails_exact_boundary_and_traces_to_missed_fact(self) -> None:
        fg = FactGraphController.from_case_dict(self.case)
        self.assertTrue(fg.ask("Как работает правило согласования скидки?").disclosed)
        self.assertTrue(fg.ask("Какая нужна маржинальность?").disclosed)

        buggy_table = DecisionTable(
            rules=[
                DecisionRule("R0_NULL", 1, "ANY", None, "IS_NULL", None, "CLARIFY"),
                DecisionRule("R1_STRICT", 2, "<", 10.0, ">=", 15.0, 1),
                DecisionRule("R2_OTHER", 3, "ANY", None, "ANY", None, 0),
            ],
            hit_policy=HitPolicy.PRIORITY,
        )
        report = verify_solution(buggy_table, self.case["boundary_tests_v1"], fg)
        self.assertEqual(report.passed_tests, 5)
        self.assertFalse(report.is_valid)
        fail = report.failures[0]
        self.assertEqual(fail.test_id, "T2_both_boundaries")
        self.assertIn("discount_boundary_inclusive", {n.fact_id for n in fail.missed_in_interview})

    def test_missing_margin_rule_fails_two_boundary_tests_and_traces(self) -> None:
        fg = FactGraphController.from_case_dict(self.case)
        fg.ask("Какие общие правила согласования скидки?")

        no_margin_table = DecisionTable(
            rules=[
                DecisionRule("R0_NULL", 1, "ANY", None, "IS_NULL", None, "CLARIFY"),
                DecisionRule("R1_NO_MARGIN", 2, "<=", 10.0, "ANY", None, 1),
                DecisionRule("R2_OTHER", 3, "ANY", None, "ANY", None, 0),
            ],
            hit_policy=HitPolicy.PRIORITY,
        )
        report = verify_solution(no_margin_table, self.case["boundary_tests_v1"], fg)
        self.assertEqual(report.passed_tests, 4)
        self.assertEqual({f.test_id for f in report.failures}, {"T3_below_margin", "T4_small_discount_low_margin"})
        for fail in report.failures:
            self.assertIn("margin_threshold_inclusive", {n.fact_id for n in fail.missed_in_interview})

    def test_missing_is_null_rule_genuinely_fails_cr5_and_traces_to_null_fact(self) -> None:
        fg = FactGraphController.from_case_dict(self.case)
        fg.ask("Как работает правило согласования скидки?")
        fg.ask("Порог 10% включительный?")
        fg.ask("Какая маржа требуется?")
        fg.activate_change_request()
        fg.ask("Есть ли изменение правила (Change Request)?")
        # Deliberately omit asking about missing/null margin

        table_without_null_guard = DecisionTable(
            rules=[
                DecisionRule("R1_AUTO_CR", 1, "<=", 7.0, ">=", 15.0, 1),
                DecisionRule("R2_ESCALATE", 2, "ANY", None, "ANY", None, 0),
            ],
            hit_policy=HitPolicy.PRIORITY,
        )
        report = verify_solution(table_without_null_guard, self.case["change_request_tests_v2"], fg)
        self.assertFalse(report.is_valid)
        self.assertEqual([f.test_id for f in report.failures], ["CR5_missing_margin"])
        self.assertEqual(report.failures[0].actual, 0)
        self.assertEqual(report.failures[0].expected, "CLARIFY")
        self.assertIn("missing_margin_handling", {n.fact_id for n in report.failures[0].missed_in_interview})

    def test_exact_single_point_boundary_gap_detected_at_discount_10(self) -> None:
        # Student wrote < 10 and > 10, forgetting exact equality discount == 10
        hole_at_10 = DecisionTable(
            rules=[
                DecisionRule("R0_NULL", 1, "ANY", None, "IS_NULL", None, "CLARIFY"),
                DecisionRule("R1_LT_10", 2, "<", 10.0, ">=", 15.0, 1),
                DecisionRule("R2_LOW_MARG", 3, "ANY", None, "<", 15.0, 0),
                DecisionRule("R3_GT_10", 4, ">", 10.0, ">=", 15.0, 0),
            ],
            hit_policy=HitPolicy.PRIORITY,
        )
        issues = hole_at_10.analyze_domain()
        gaps = [i for i in issues if i.kind == "GAP"]
        self.assertEqual(len(gaps), 1)
        self.assertEqual(gaps[0].sample_discount, 10.0)
        self.assertGreaterEqual(gaps[0].sample_margin, 15.0)

    def test_static_domain_analyzer_detects_gap_on_incomplete_table(self) -> None:
        incomplete = DecisionTable(
            rules=[DecisionRule("ONLY_AUTO", 1, "<=", 10.0, ">=", 15.0, 1)],
            hit_policy=HitPolicy.PRIORITY,
        )
        issues = incomplete.analyze_domain()
        kinds = {i.kind for i in issues}
        self.assertIn("GAP", kinds)
        self.assertIn("GAP_NULL", kinds)
        report = verify_solution(incomplete, self.case["boundary_tests_v1"])
        self.assertFalse(report.is_valid)

    def test_unique_hit_policy_flags_overlapping_rules(self) -> None:
        overlapping = DecisionTable.from_raw_rules(self.case["reference_rules_v1"], HitPolicy.UNIQUE)
        issues = overlapping.analyze_domain()
        self.assertTrue(any(i.kind == "CONFLICT" for i in issues))
        report = verify_solution(overlapping, self.case["boundary_tests_v1"])
        self.assertFalse(report.is_valid)

    def test_fact_graph_blocks_premature_detail_and_no_hallucination(self) -> None:
        fg = FactGraphController.from_case_dict(self.case)
        turn_early = fg.ask("Скидка 10 процентов включительно?")
        self.assertFalse(turn_early.disclosed)
        self.assertTrue(turn_early.blocked_reason and turn_early.blocked_reason.startswith("missing_prerequisites"))

        turn_irrelevant = fg.ask("Какой цвет логотипа компании?")
        self.assertFalse(turn_irrelevant.disclosed)
        self.assertEqual(turn_irrelevant.blocked_reason, "no_fact_match")

    def test_change_request_10_to_7_regression_and_missing_margin(self) -> None:
        fg = FactGraphController.from_case_dict(self.case)
        fg.ask("Как работает правило согласования скидки?")
        fg.ask("Порог 10 процентов включительно?")
        fg.ask("Какая маржа требуется?")
        fg.ask("Что делать, если маржа отсутствует?")
        self.assertEqual(fg.ask("Есть ли изменение правила (Change Request)?").blocked_reason, "no_fact_match")

        fg.activate_change_request()
        self.assertTrue(fg.ask("Какой актуальный порог после change request?").disclosed)

        old_v1 = DecisionTable.from_raw_rules(self.case["reference_rules_v1"], HitPolicy.PRIORITY)
        old_cr_report = verify_solution(old_v1, self.case["change_request_tests_v2"], fg)
        self.assertEqual([f.test_id for f in old_cr_report.failures], ["CR3_affected_9_20"])

        new_v2 = DecisionTable.from_raw_rules(self.case["reference_rules_cr_v2"], HitPolicy.PRIORITY)
        new_cr_report = verify_solution(new_v2, self.case["change_request_tests_v2"], fg)
        self.assertTrue(new_cr_report.is_valid)
        self.assertEqual(new_cr_report.passed_tests, 5)


if __name__ == "__main__":
    unittest.main()
