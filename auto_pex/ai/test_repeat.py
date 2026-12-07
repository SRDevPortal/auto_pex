"""Synthetic regression for mixed-history repeats; never calls a model or live ERP."""

import copy
import json
from unittest.mock import MagicMock, patch

import frappe

from auto_pex.ai import history, prescriptions, provider, workflow
from auto_pex.ai import test_followup as fixtures
from auto_pex.ai.repeat import repeat_baseline, validate_pack_rules
from auto_pex.ai.schema import ProposalValidationError, encounter_snapshot, fingerprint
from auto_pex.ai.test_followup import Base, catalog, context, proposal, settings


def repeat_case():
	clinical, permitted, value = context(), catalog(), proposal()
	clinical["current"]["notes"]["sr_notes"] = "SAME CONDITION REPEAT LAST FOLLOW UP\nSTAFF 11:23"
	base_row, base_medicine = value["items"][0], permitted["medications"][0]

	def row(name):
		return {
			**copy.deepcopy(base_row),
			"medication": name,
			"drug_code": "ITEM-" + name,
			"source_ids": ["LATEST"],
			"dispensing_quantity": 1,
			"dispensing_uom": "PCS",
		}

	permitted["medications"] = [
		{
			**copy.deepcopy(base_medicine),
			"medication": name,
			"drug_codes": ["ITEM-" + name],
			"drug_code_uoms": {"ITEM-" + name: ["PCS"]},
		}
		for name in "ABCDEFGH"
	]
	permitted["rules"] = {
		"H": {
			"repeat_dispensing": [
				{
					"drug_code": "ITEM-H",
					"period": "PERIOD-1",
					"dispensing_quantity": 2,
					"dispensing_uom": "PCS",
				}
			]
		}
	}
	base_source = clinical["previous"][0]
	clinical["previous"] = [
		{
			**copy.deepcopy(base_source),
			"id": "OLD",
			"date": "2026-08-01",
			"prescriptions": [row(n) for n in "ABH"],
		},
		{
			**copy.deepcopy(base_source),
			"id": "LATEST",
			"date": "2026-09-01",
			"prescriptions": [row(n) for n in "ACDEFG"],
		},
		{
			**copy.deepcopy(base_source),
			"id": "NOTES-ONLY",
			"date": "2026-09-15",
			"docstatus": 0,
			"prescriptions": [],
		},
	]
	value["items"] = [row(name) for name in "ABCDEH"]
	value["items"][0]["rationale"] = "Continued from HLC-ENC-2026-NOT-SUPPLIED"
	value["items"][3]["source_ids"] = ["HLC-ENC-2026-UNKNOWN"]
	value["items"][4]["drug_code"] = "E"
	return clinical, permitted, value


class RepeatTests(Base):
	def test_no_change_in_condition_is_not_a_negated_repeat(self):
		for text in (
			"No change in condition. Repeat last prescription.",
			"No improvement. Repeat last follow up.",
			"NO CHANGE REPEAT LAST FOLLOW UP",
		):
			clinical, _, _ = repeat_case()
			clinical["current"]["notes"]["sr_notes"] = text
			self.assertEqual(repeat_baseline(clinical)["issues"], [])
		for text in (
			"Do not repeat last prescription",
			"Not advised to repeat last prescription",
			"No change in condition; repeat last prescription but remove A",
		):
			clinical["current"]["notes"]["sr_notes"] = text
			self.assertTrue(repeat_baseline(clinical)["issues"])

	def test_duplicate_baseline_is_not_silently_collapsed_to_one_row(self):
		clinical, _, _ = repeat_case()
		rows = clinical["previous"][1]["prescriptions"]
		rows.append(copy.deepcopy(rows[0]))
		self.assertIn("duplicate medicines", repeat_baseline(clinical)["issues"][0]["reason"])

	def test_repeat_request_in_encounter_instructions_enforces_scope_and_quantity(self):
		clinical, permitted, value = repeat_case()
		clinical["current"]["notes"]["sr_notes"] = "Same condition"
		clinical["current"]["instruction"] = "Repeat last prescription. Send A 3 PCS"
		baseline = repeat_baseline(clinical)
		self.assertEqual(baseline["mode"], "repeat_with_quantity_overrides")
		self.assertEqual(baseline["quantity_overrides"][0]["dispensing_quantity"], 3)
		with self.assertRaises(ProposalValidationError):
			prescriptions.validate_complete(value, permitted, history.source_ids(clinical), 20, clinical)

	def test_all_discrepancies_are_reported_together_before_any_rows_are_accepted(self):
		clinical, permitted, value = repeat_case()
		original = copy.deepcopy(value)
		with self.assertRaises(ProposalValidationError) as error:
			prescriptions.validate_for_review(value, permitted, history.source_ids(clinical), 20, clinical)
		issues = error.exception.issues
		self.assertEqual(issues[0]["field"], "items")
		self.assertEqual({i["medication"] for i in issues if "medication" in i}, {"F", "G"})
		for row, field in (
			(1, "rationale"),
			(2, "source_ids"),
			(2, "medication"),
			(4, "source_ids"),
			(5, "drug_code"),
			(6, "source_ids"),
			(6, "medication"),
			(6, "dispensing_quantity"),
		):
			self.assertTrue(any(i.get("row") == row and i["field"] == field for i in issues), (row, field))
		self.assertIn("Allowed values: ITEM-E", str(error.exception))
		self.assertIn("Expected: 2", str(error.exception))
		self.assertEqual(value, original)

	def test_baseline_is_latest_submitted_prescription_independent_of_history_order(self):
		clinical, _, _ = repeat_case()
		for _ in range(2):
			baseline = repeat_baseline(clinical)
			self.assertEqual(baseline["source_id"], "LATEST")
			self.assertEqual(baseline["issues"], [])
			clinical["previous"].reverse()

	def test_ambiguous_baseline_and_explicit_changes_require_clarification(self):
		for mode in ("same_date", "no_submitted", "newer_draft", "add", "count", "negated"):
			with self.subTest(mode=mode):
				clinical, _, _ = repeat_case()
				if mode == "same_date":
					clinical["previous"][0]["date"] = "2026-09-01"
				elif mode == "no_submitted":
					for source in clinical["previous"]:
						source["docstatus"] = 0
				elif mode == "newer_draft":
					clinical["previous"][-1]["prescriptions"] = proposal()["items"]
				else:
					clinical["current"]["notes"]["sr_notes"] = {
						"add": "Repeat last follow up and add MED-X",
						"count": "Repeat last follow up, 3 bottles",
						"negated": "Do not repeat last follow up",
					}[mode]
				baseline = repeat_baseline(clinical)
				if mode != "count":
					self.assertIsNone(baseline["source_id"])
				self.assertTrue(baseline["issues"])

	def test_valid_complete_repeat_passes_and_nonrepeat_additions_remain_supported(self):
		clinical, permitted, value = repeat_case()
		value["items"] = copy.deepcopy(clinical["previous"][1]["prescriptions"])
		prescriptions.validate_complete(value, permitted, history.source_ids(clinical), 20, clinical)
		clinical["current"]["notes"]["sr_notes"] = "Add H"
		value["items"] = [
			{**value["items"][0], "medication": "H", "drug_code": "ITEM-H", "source_ids": ["CURRENT"]}
		]
		prescriptions.validate_complete(value, permitted, history.source_ids(clinical), 20, clinical)

	def test_every_historical_citation_must_contain_the_medicine_even_outside_repeat(self):
		clinical, permitted, value = repeat_case()
		clinical["current"]["notes"]["sr_notes"] = "Updated notes"
		value["items"] = [value["items"][1]]
		value["items"][0]["source_ids"] = ["OLD", "LATEST"]
		with self.assertRaisesRegex(ProposalValidationError, "does not contain"):
			prescriptions.validate_complete(value, permitted, history.source_ids(clinical), 20, clinical)

	def test_malformed_rows_do_not_prevent_other_rows_from_being_checked(self):
		for malformed in (None, [], {"medication": []}, {"medication": "A", "drug_code": []}):
			clinical, permitted, value = repeat_case()
			value["items"][0] = malformed
			with self.assertRaises(ProposalValidationError) as error:
				prescriptions.validate_complete(value, permitted, history.source_ids(clinical), 20, clinical)
			self.assertTrue(
				any(i.get("row") == 5 and i["field"] == "drug_code" for i in error.exception.issues)
			)
			self.assertTrue(
				any(i.get("row") == 6 and i["field"] == "dispensing_quantity" for i in error.exception.issues)
			)

	def test_pack_rules_are_exact_and_never_apply_to_another_period(self):
		clinical, permitted, value = repeat_case()
		value["items"] = [copy.deepcopy(clinical["previous"][0]["prescriptions"][-1])]
		clinical["previous"][1]["prescriptions"] = copy.deepcopy(value["items"])
		value["items"][0]["dispensing_quantity"] = 2
		prescriptions.validate_complete(value, permitted, history.source_ids(clinical), 20, clinical)
		value["items"][0]["dispensing_quantity"] = 1
		with self.assertRaisesRegex(ProposalValidationError, "pack rule"):
			prescriptions.validate_complete(value, permitted, history.source_ids(clinical), 20, clinical)
		value["items"][0]["period"] = "PERIOD-2"
		permitted["periods"].append("PERIOD-2")
		prescriptions.validate_complete(value, permitted, history.source_ids(clinical), 20, clinical)
		value["items"][0]["dispensing_quantity"] = 1.5
		with self.assertRaisesRegex(ProposalValidationError, "whole number"):
			prescriptions.validate_complete(value, permitted, history.source_ids(clinical), 20, clinical)

	def test_pack_configuration_rejects_ambiguous_and_invalid_counts(self):
		rule = repeat_case()[1]["rules"]["H"]["repeat_dispensing"][0]
		validate_pack_rules([rule])
		for invalid in (
			None,
			{},
			[rule, rule],
			[{**rule, "dispensing_quantity": True}],
			[{**rule, "dispensing_quantity": 0}],
			[{**rule, "dispensing_quantity": 1.5}],
			[{**rule, "dispensing_uom": "ml"}],
			[{**rule, "period": ""}],
		):
			with self.assertRaises(ValueError):
				validate_pack_rules(invalid)

	def test_same_day_override_requires_reconciliation_before_unchanged_repeat(self):
		clinical, _, _ = repeat_case()
		clinical["previous"].append(
			{
				"id": "SAME-DAY",
				"date": clinical["current"]["date"],
				"docstatus": 0,
				"encounter_type": "Followup",
				"prescriptions": [],
				"notes": {"sr_notes": "SEND ONLY MED-1, 2 PCS"},
			}
		)
		baseline = repeat_baseline(clinical)
		self.assertIsNone(baseline["source_id"])
		self.assertTrue(baseline["issues"])

	def test_separate_encounter_instructions_cannot_be_ignored_by_repeat(self):
		for instruction in ("DO NOT SEND MED-1", "Don't send MED-1", "Omit MED-1"):
			for source_location in ("current", "same_day"):
				with self.subTest(instruction=instruction, location=source_location):
					clinical, _, _ = repeat_case()
					if source_location == "current":
						clinical["current"]["instruction"] = instruction
					else:
						clinical["previous"].append(
							{
								"id": "SAME-DAY",
								"date": clinical["current"]["date"],
								"docstatus": 0,
								"prescriptions": [],
								"notes": {},
								"instruction": instruction,
							}
						)
					baseline = repeat_baseline(clinical)
					self.assertIsNone(baseline["source_id"])
					self.assertTrue(baseline["issues"])

	def test_generation_persists_full_audit_and_never_populates_failed_rows(self):
		doc, config, _, draft = fixtures.WorkflowTests.make_review(self)
		clinical, permitted, value = repeat_case()
		doc.sr_notes = clinical["current"]["notes"]["sr_notes"]
		draft.input_hash = fingerprint(encounter_snapshot(doc))
		draft.status, draft.requested_by, draft.items = "Queued", "reviewer", []
		with (
			patch.object(frappe, "set_user"),
			patch.object(workflow, "check_reviewer"),
			patch.object(workflow, "get_settings", return_value=config),
			patch.object(frappe, "cache", MagicMock()),
			patch.object(history, "fetch_history", return_value=clinical),
			patch.object(history, "medication_catalog", return_value=permitted),
			patch.object(provider, "generate", return_value=(value, "response", {})),
			patch.object(
				frappe,
				"get_doc",
				side_effect=lambda kind, *a, **kw: doc if kind == "Patient Encounter" else draft,
			),
		):
			workflow.generate_draft("DRAFT")
		self.assertEqual(draft.status, "Failed", draft.get("failure_reason"))
		self.assertEqual(draft.items, [])
		self.assertEqual(json.loads(draft.original_response), value)
		audit = json.loads(draft.context_json)["proposal_validation"]
		self.assertEqual(audit["repeat_baseline"]["source_id"], "LATEST")
		self.assertGreater(len(audit["issues"]), 6)
		doc.save.assert_not_called()

	def test_approval_rechecks_repeat_evidence_before_writing(self):
		doc, config, _, draft = fixtures.WorkflowTests.make_review(self)
		clinical, permitted, value = repeat_case()
		doc.sr_notes = clinical["current"]["notes"]["sr_notes"]
		draft.input_hash = fingerprint(encounter_snapshot(doc))
		draft.context_hash = workflow.context_hash(clinical, permitted)
		self.db.get_value.return_value = "PRACTITIONER"
		with (
			patch.object(workflow, "_review_document", return_value=draft),
			patch.object(workflow, "get_settings", return_value=config),
			patch.object(workflow, "proposal_from_draft", return_value=value),
			patch.object(history, "fetch_history", return_value=clinical),
			patch.object(history, "medication_catalog", return_value=permitted),
			patch.object(
				frappe,
				"get_doc",
				side_effect=lambda kind, *a, **kw: doc if kind == "Patient Encounter" else draft,
			),
			self.assertRaises(ProposalValidationError),
		):
			workflow.approve_draft("DRAFT", draft.modified)
		doc.save.assert_not_called()
