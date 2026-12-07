"""User-supplied offline replay, with pasted Markdown escaping/indentation repaired.

Run with Python 3 and the adjacent de-identified JSON fixture.
"""

import json
import math
import unittest
from copy import deepcopy
from pathlib import Path

fixture = json.loads(Path(__file__).with_name("auto_pex_mock_2026-12-01.json").read_text())


def check(rows, expected, catalog, history):
    issues = []
    names = [row["medication"] for row in rows]
    if len(set(names)) != len(names):
        issues.append(("plan", "duplicate"))
    if set(names) != set(expected):
        issues.append(("plan", "scope"))
    for index, row in enumerate(rows, 1):
        name = row["medication"]
        item = catalog.get(name)
        if not item:
            issues.append((index, "medication"))
            continue
        if row["drug_code"] not in item["codes"]:
            issues.append((index, "drug_code"))
        elif row["unit"] not in {"PCS", "Nos"}.intersection(item["codes"][row["drug_code"]]):
            issues.append((index, "unit"))
        quantity = row["quantity"]
        if type(quantity) not in (float, int) or not math.isfinite(quantity) or quantity <= 0 or quantity != expected.get(name, quantity):
            issues.append((index, "quantity"))
        if row["form"] != item["form"] or row["drug_class"] != item["drug_class"]:
            issues.append((index, "form_or_class"))
        if row["duration"] not in fixture["periods"] or row["dosage"] not in fixture["dosages"]:
            issues.append((index, "schedule_id"))
        if "twice a day" in row["instruction"].lower() and not fixture["dosages"].get(row["dosage"]):
            issues.append((index, "frequency_unverified"))
        if not row["sources"] or any(ref not in history for ref in row["sources"]):
            issues.append((index, "source_id"))
        elif not any(name in history[ref] for ref in row["sources"]):
            issues.append((index, "continuation_evidence"))
        if any(ref not in history for ref in row["rationale_refs"]):
            issues.append((index, "rationale_reference"))
    return issues


def replay(rows, expected):
    return check(rows, expected, fixture["catalog"], fixture["history"])


class MockTests(unittest.TestCase):
    def test_saved_output(self):
        issues = replay(fixture["rows"], fixture["repeat_expected"])
        self.assertEqual(set(issues), {
            ("plan", "scope"), (1, "rationale_reference"), (2, "continuation_evidence"),
            (4, "source_id"), (5, "drug_code"), (6, "frequency_unverified"),
            (6, "continuation_evidence"),
        })
        syrup = fixture["rows"][-1]
        self.assertIn((1, "quantity"), replay([syrup], {syrup["medication"]: 2}))

    def test_valid_repeat(self):
        self.assertEqual(replay(fixture["positive"], fixture["repeat_expected"]), [])

    def test_explicit_count_and_restricted_scope(self):
        row = deepcopy(fixture["positive"][0])
        row["quantity"] = 3
        self.assertEqual(replay([row], {row["medication"]: 3}), [])
        self.assertIn(("plan", "scope"), replay([row, fixture["positive"][1]], {row["medication"]: 3}))

    def test_item_unit_and_quantity(self):
        for unit in ("Celsius", "Acre", "Kilometer", "Nos"):
            row = dict(fixture["positive"][0], unit=unit)
            self.assertIn((1, "unit"), replay([row], {row["medication"]: 1}))
        for value in (0, -1, None, float("nan")):
            row = dict(fixture["positive"][0], quantity=value)
            self.assertIn((1, "quantity"), replay([row], {row["medication"]: 1}))


if __name__ == "__main__":
    unittest.main(verbosity=2)
