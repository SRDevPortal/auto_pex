"""Quantity overrides must survive the same generation and approval validators."""

import json
from copy import deepcopy
from unittest.mock import MagicMock, patch

import frappe

from auto_pex.ai import history, prescriptions, provider, workflow
from auto_pex.ai import test_followup as fixtures
from auto_pex.ai.repeat import repeat_baseline
from auto_pex.ai.schema import TABLES, ProposalValidationError, encounter_snapshot, fingerprint
from auto_pex.ai.test_followup import Base
from auto_pex.ai.test_repeat import repeat_case


def case():
	clinical, permitted, value = repeat_case()
	value["items"] = deepcopy(clinical["previous"][1]["prescriptions"])
	for med in ("A", "C"):
		permitted["rules"][med] = {
			"repeat_dispensing": [
				{
					"drug_code": "ITEM-" + med,
					"period": "PERIOD-1",
					"dispensing_quantity": 1,
					"dispensing_uom": "PCS",
				}
			]
		}
	return clinical, permitted, value


class QuantityOverrideTests(Base):
	def validate(self, clinical, permitted, value):
		prescriptions.validate_complete(value, permitted, history.source_ids(clinical), 20, clinical)

	def test_generation_keeps_override_and_audits_its_source(self):
		doc, config, _, draft = fixtures.WorkflowTests.make_review(self)
		clinical, permitted, value = case()
		clinical["current"]["notes"]["sr_notes"] = "Repeat last prescription. Send A 3 PCS"
		doc.sr_notes = clinical["current"]["notes"]["sr_notes"]
		draft.input_hash = fingerprint(encounter_snapshot(doc))
		draft.status, draft.requested_by = "Queued", "reviewer"
		value["items"][0].update(dispensing_quantity=3, source_ids=["LATEST", "CURRENT"])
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
		self.assertIn(draft.status, ("Ready", "Needs Review"), draft.get("failure_reason"))
		self.assertEqual(draft.items[0]["dispensing_quantity"], 3)
		audit = json.loads(draft.context_json)["proposal_validation"]["repeat_baseline"]
		self.assertEqual(audit["quantity_overrides"][0]["source_ids"], ["CURRENT"])
		self.assertTrue(all(not doc.get(table) for table in TABLES.values()))

	def test_approval_rejects_changed_count_then_applies_supported_count(self):
		doc, config, _, draft = fixtures.WorkflowTests.make_review(self)
		clinical, permitted, value = case()
		clinical["current"]["notes"]["sr_notes"] = "Repeat last prescription. Send A 3 PCS"
		doc.sr_notes = clinical["current"]["notes"]["sr_notes"]
		draft.input_hash = fingerprint(encounter_snapshot(doc))
		draft.context_hash = workflow.context_hash(clinical, permitted)
		value["items"][0].update(dispensing_quantity=2, source_ids=["LATEST", "CURRENT"])
		self.db.get_value.return_value = "PRACTITIONER"
		with (
			patch.object(workflow, "_review_document", return_value=draft),
			patch.object(workflow, "get_settings", return_value=config),
			patch.object(workflow, "proposal_from_draft", return_value=value),
			patch.object(history, "fetch_history", return_value=clinical),
			patch.object(history, "medication_catalog", return_value=permitted),
			patch.object(frappe, "get_meta", return_value=MagicMock()),
			patch.object(workflow, "now_datetime", return_value="now"),
			patch.object(
				frappe,
				"get_doc",
				side_effect=lambda kind, *a, **kw: doc if kind == "Patient Encounter" else draft,
			),
		):
			with self.assertRaisesRegex(ProposalValidationError, "explicit current quantity"):
				workflow.approve_draft("DRAFT", draft.modified)
			doc.save.assert_not_called()
			value["items"][0]["dispensing_quantity"] = 3
			workflow.approve_draft("DRAFT", draft.modified)
		self.assertEqual(draft.status, "Approved")
		applied = [row for table in TABLES.values() for row in doc.get(table, [])]
		self.assertEqual(
			next(row for row in applied if row["medication"] == "A")["auto_pex_dispensing_quantity"], 3
		)

	def test_current_counts_override_defaults_without_changing_scope(self):
		clinical, permitted, value = case()
		clinical["current"]["notes"]["sr_notes"] = "Repeat last prescription. Send A - 3 PCS and C - 2 PC."
		for row, count in zip(value["items"][:2], (3, 2), strict=True):
			row.update(dispensing_quantity=count, source_ids=["LATEST", "CURRENT"])
		self.assertEqual(repeat_baseline(clinical)["mode"], "repeat_with_quantity_overrides")
		self.validate(clinical, permitted, value)
		accepted, issues = prescriptions.validate_for_review(
			value, permitted, history.source_ids(clinical), 20, clinical
		)
		self.assertEqual(accepted, value)
		self.assertEqual(issues, [])
		value["items"].pop()
		with self.assertRaisesRegex(ProposalValidationError, "missing"):
			self.validate(clinical, permitted, value)

	def test_same_day_followup_count_is_valid_evidence_not_a_prescription(self):
		clinical, permitted, value = case()
		clinical["previous"].append(
			{
				"id": "FOLLOWUP",
				"date": clinical["current"]["date"],
				"encounter_type": "Followup",
				"docstatus": 0,
				"prescriptions": [],
				"notes": {},
				"instruction": "Send A: 3 PCS",
			}
		)
		value["items"][0].update(
			dispensing_quantity=3,
			source_ids=["LATEST", "FOLLOWUP"],
			rationale="Count from FOLLOWUP; medicine from LATEST",
		)
		self.validate(clinical, permitted, value)
		value["items"][0]["source_ids"] = ["FOLLOWUP"]
		with self.assertRaisesRegex(ProposalValidationError, "selected repeat prescription"):
			self.validate(clinical, permitted, value)

	def test_wrong_count_missing_instruction_citation_and_unaffected_default(self):
		clinical, permitted, value = case()
		clinical["current"]["instruction"] = "Send A 3 PCS"
		with self.assertRaises(ProposalValidationError) as error:
			self.validate(clinical, permitted, value)
		self.assertTrue(
			any(
				i["field"] == "dispensing_quantity" and i["expected_value"] == 3
				for i in error.exception.issues
			)
		)
		self.assertTrue(any(i["field"] == "source_ids" for i in error.exception.issues))
		value["items"][0].update(dispensing_quantity=3, source_ids=["LATEST", "CURRENT"])
		value["items"][1]["dispensing_quantity"] = 3
		with self.assertRaisesRegex(ProposalValidationError, "pack rule"):
			self.validate(clinical, permitted, value)

	def test_invalid_ambiguous_or_unscoped_quantities_are_not_defaulted(self):
		for instruction in (
			"3 PCS",
			"Send A 2 or 3 PCS",
			"Send A 0 PCS",
			"Send A -3 PCS",
			"Send A 1.5 PCS",
			"Send A two PCS",
			"Send A 3 bottles",
			"Send A 3 ml",
			"Send UNKNOWN 3 PCS",
			"Send A and C 3 PCS",
			"Do not send A 3 PCS",
		):
			with self.subTest(instruction=instruction):
				clinical, permitted, value = case()
				clinical["current"]["instruction"] = instruction
				self.assertTrue(repeat_baseline(clinical)["issues"])
				with self.assertRaises(ProposalValidationError):
					self.validate(clinical, permitted, value)

	def test_conflicting_notes_block_even_when_a_proposal_matches_one(self):
		clinical, permitted, value = case()
		clinical["current"]["instruction"] = "Send A 3 PCS"
		clinical["previous"].append(
			{
				"id": "FOLLOWUP",
				"date": clinical["current"]["date"],
				"encounter_type": "Followup",
				"docstatus": 0,
				"prescriptions": [],
				"notes": {"sr_notes": "Send A 2 PCS"},
			}
		)
		value["items"][0].update(dispensing_quantity=3, source_ids=["LATEST", "CURRENT"])
		with self.assertRaisesRegex(ProposalValidationError, "conflicting"):
			self.validate(clinical, permitted, value)

	def test_unique_short_codes_and_html_notes_resolve_to_exact_medicines(self):
		clinical, _, _ = case()
		clinical["previous"][1]["prescriptions"][0]["medication"] = "BL-04 (DROP) 30 ML"
		clinical["current"]["notes"]["sr_notes"] = (
			"<p>Repeat last prescription</p><p>Send BL-04 — 3 PCS</p><p>C: 2 Nos</p>"
		)
		baseline = repeat_baseline(clinical)
		self.assertEqual(baseline["issues"], [])
		self.assertEqual(baseline["quantity_overrides"][0]["medication"], "BL-04 (DROP) 30 ML")
		self.assertEqual(baseline["quantity_overrides"][1]["dispensing_uom"], "Nos")
		clinical["previous"][1]["prescriptions"][1]["medication"] = "BL-04 (DROP) 60 ML"
		self.assertTrue(repeat_baseline(clinical)["issues"])

	def test_current_unit_still_must_be_permitted_by_item(self):
		clinical, permitted, value = case()
		clinical["current"]["instruction"] = "A: 3 Nos"
		value["items"][0].update(
			dispensing_quantity=3, dispensing_uom="Nos", source_ids=["LATEST", "CURRENT"]
		)
		with self.assertRaisesRegex(ProposalValidationError, "dispensing_uom"):
			self.validate(clinical, permitted, value)

	def test_old_notes_are_not_current_quantity_orders(self):
		clinical, permitted, value = case()
		clinical["previous"][0]["notes"]["sr_notes"] = "Send A 3 PCS"
		self.validate(clinical, permitted, value)
		self.assertEqual(repeat_baseline(clinical)["quantity_overrides"], [])

	def test_other_clinical_fields_and_same_day_orders_cannot_override(self):
		for location in ("complaints", "other_order"):
			clinical, permitted, value = case()
			if location == "complaints":
				clinical["current"]["notes"]["sr_complaints"] = "Send A 3 PCS"
			else:
				clinical["previous"].append(
					{
						"id": "ORDER",
						"date": clinical["current"]["date"],
						"encounter_type": "Order",
						"docstatus": 0,
						"prescriptions": [],
						"notes": {"sr_notes": "Send A 3 PCS"},
					}
				)
			with self.assertRaisesRegex(ProposalValidationError, "quantity instruction is ambiguous"):
				self.validate(clinical, permitted, value)
