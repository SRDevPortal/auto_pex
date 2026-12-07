"""Administration frequency is independent of dispensing pack count."""

import copy

from auto_pex.ai import prescriptions
from auto_pex.ai.dosage import dosage_issues
from auto_pex.ai.schema import ProposalValidationError
from auto_pex.ai.test_followup import Base, catalog, proposal
from auto_pex.ai.test_repeat import repeat_case


class DosageTests(Base):
	def test_empty_schedule_reports_frequency_without_changing_pack_count(self):
		value, permitted = proposal(), catalog()
		value["items"][0].update(instruction="1 teaspoon twice a day", dispensing_quantity=2)
		permitted["dosage_definitions"] = [{"name": "DOSAGE-1", "schedule": []}]
		original = copy.deepcopy(value)
		with self.assertRaisesRegex(ProposalValidationError, "schedule is empty") as error:
			prescriptions.validate_complete(value, permitted, {"PREV-1"}, 20, {})
		self.assertEqual({issue["field"] for issue in error.exception.issues}, {"dosage"})
		self.assertEqual(value, original)

	def test_consistent_twice_daily_schedule_passes_with_zero_midday_dose(self):
		value, permitted = proposal(), catalog()
		value["items"][0]["instruction"] = "Take twice a day"
		permitted["dosage_definitions"] = [
			{
				"name": "DOSAGE-1",
				"schedule": [
					{"strength": 1, "strength_time": "Morning"},
					{"strength": 0, "strength_time": "Afternoon"},
					{"strength": 1, "strength_time": "Evening"},
				],
			}
		]
		self.assertEqual(dosage_issues(value, permitted), [])
		permitted["dosage_definitions"][0]["schedule"].pop()
		self.assertEqual(dosage_issues(value, permitted)[0]["field"], "dosage")

	def test_missing_or_invalid_schedule_is_actionable_and_collects_other_errors(self):
		value, permitted = proposal(), catalog()
		value["items"][0].update(instruction="Take twice daily", source_ids=["UNKNOWN"], drug_code="WRONG")
		for schedule in (
			None,
			[],
			[{"strength": -1}],
			[{"strength": None}],
			[{"strength": float("nan")}],
			[{"strength": True}],
			[{"strength": 10**400}],
		):
			permitted["dosage_definitions"] = [{"name": "DOSAGE-1", "schedule": schedule}]
			issues = prescriptions.collect_issues(value, permitted, {"PREV-1"}, 20, {})
			self.assertTrue(
				{"dosage", "source_ids", "drug_code"}.issubset({issue["field"] for issue in issues})
			)

	def test_pack_count_is_not_a_frequency(self):
		value = proposal()
		value["items"][0]["instruction"] = "Supply 2 bottles"
		self.assertEqual(dosage_issues(value, catalog()), [])

	def test_unchanged_repeat_compares_dose_form_and_directions(self):
		clinical, permitted, value = repeat_case()
		value["items"] = copy.deepcopy(clinical["previous"][1]["prescriptions"])
		value["items"][0].update(dosage="OTHER-DOSE", dosage_form="OTHER-FORM", instruction="New directions")
		issues = prescriptions.collect_issues(value, permitted, {"LATEST"}, 20, clinical)
		for field in ("dosage", "dosage_form", "instruction"):
			self.assertTrue(
				any(issue["field"] == field and issue.get("source_id") == "LATEST" for issue in issues)
			)
		value["items"][0] = copy.deepcopy(clinical["previous"][1]["prescriptions"][0])
		value["items"][0]["instruction"] = "  INSTRUCTIONS  "
		self.assertEqual(prescriptions.collect_issues(value, permitted, {"LATEST"}, 20, clinical), [])
