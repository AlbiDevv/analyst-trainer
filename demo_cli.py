"""CLI demonstration of FSM Fact Graph + DMN Decision Table Verifier + Change Request."""
from pathlib import Path

from src.decision_table import DecisionRule, DecisionTable, HitPolicy, verify_solution
from src.fact_graph import FactGraphController, load_case


def main() -> None:
    case = load_case(Path(__file__).resolve().parent / "cases" / "discount_approval_v1.json")
    fg = FactGraphController.from_case_dict(case)

    print(f"=== Кейс: {case['title']} ===")
    for q in [
        "Как в целом работает правило согласования скидки?",
        "Какая минимальная маржа требуется после скидки?",
    ]:
        turn = fg.ask(q)
        print(f"Стажёр: {q}\nЗаказчик: {turn.reply}\n")

    print("--- 1. Стажёр сдал таблицу со строгим порогом (< 10%) и без проверки пустой маржи ---")
    student_table = DecisionTable(
        rules=[
            DecisionRule("R1_STUDENT", 1, "<", 10.0, ">=", 15.0, 1),
            DecisionRule("R2_DEFAULT", 2, "ANY", None, "ANY", None, 0),
        ],
        hit_policy=HitPolicy.PRIORITY,
    )
    rep = verify_solution(student_table, case["boundary_tests_v1"], fg)
    print(f"Пройдено базовых тестов: {rep.passed_tests}/{rep.total_tests}")
    for fail in rep.failures:
        print(
            f"[ОШИБКА {fail.test_id}] discount={fail.discount}%, margin={fail.margin}% -> "
            f"ожидалось={fail.expected}, получено={fail.actual} ({fail.note})"
        )
        for missed in fail.missed_in_interview:
            print(f"  -> Трассировка к интервью: не уточнён узел '{missed.fact_id}' ({missed.intent})")

    print("\n--- 2. Стажёр уточнил границу 10% и обработку NULL-маржи, прошёл v1 (6/6), запускается Change Request ---")
    print("Заказчик:", fg.ask("Порог 10 процентов включительно или строго?").reply)
    print("Заказчик:", fg.ask("Что делать, если маржа не указана (отсутствует)?").reply)
    fixed_v1 = DecisionTable.from_raw_rules(case["reference_rules_v1"], HitPolicy.PRIORITY)
    print(f"Проверка v1: пройдено {verify_solution(fixed_v1, case['boundary_tests_v1'], fg).passed_tests}/6")

    fg.activate_change_request()
    cr_turn = fg.ask("Есть ли изменение правила (Change Request)?")
    print(f"Заказчик (Change Request): {cr_turn.reply}")
    fixed_v2 = DecisionTable.from_raw_rules(case["reference_rules_cr_v2"], HitPolicy.PRIORITY)
    cr_rep = verify_solution(fixed_v2, case["change_request_tests_v2"], fg)
    print(f"Проверка Change Request (v2): пройдено {cr_rep.passed_tests}/{cr_rep.total_tests}, valid={cr_rep.is_valid}")


if __name__ == "__main__":
    main()
