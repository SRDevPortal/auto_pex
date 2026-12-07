"""Malformed model output must report findings, never abort the remaining checks."""

from copy import deepcopy

from auto_pex.ai import history, prescriptions
from auto_pex.ai.repeat import repeat_baseline, validate_pack_rules
from auto_pex.ai.schema import MAX_PACK_COUNT, validate_proposal
from auto_pex.ai.test_followup import Base
from auto_pex.ai.test_repeat import repeat_case


class ValidationEdgeTests(Base):
	def test_pack_counts_cannot_pass_validation_then_overflow_erp_storage(self):
		clinical, catalog, value = repeat_case()
		value["items"] = deepcopy(clinical["previous"][1]["prescriptions"])
		value["items"][0]["dispensing_quantity"] = MAX_PACK_COUNT
		validate_proposal(value, history.source_ids(clinical), 20)
		value["items"][0]["dispensing_quantity"] += 1
		issues = prescriptions.collect_issues(value, catalog, history.source_ids(clinical), 20, clinical)
		self.assertTrue(any("storage limit" in issue["reason"] for issue in issues))
		clinical["current"]["instruction"] = f"Send A {MAX_PACK_COUNT + 1} PCS"
		self.assertTrue(repeat_baseline(clinical)["issues"])
		with self.assertRaises(ValueError):
			validate_pack_rules(
				[
					{
						"drug_code": "ITEM-A",
						"period": "PERIOD-1",
						"dispensing_quantity": MAX_PACK_COUNT + 1,
						"dispensing_uom": "PCS",
					}
				]
			)

	def test_invalid_field_types_and_extreme_numbers_do_not_crash_collection(self):
		clinical, catalog, value = repeat_case()
		for field in value["items"][0]:
			for invalid in (None, True, [], {}, 0, float("nan"), 10**400):
				with self.subTest(field=field, type=type(invalid).__name__):
					changed = deepcopy(value)
					changed["items"][0][field] = invalid
					issues = prescriptions.collect_issues(
						changed, catalog, history.source_ids(clinical), 20, clinical
					)
					self.assertTrue(issues)
					self.assertTrue(any(i.get("row") == 5 and i["field"] == "drug_code" for i in issues))
