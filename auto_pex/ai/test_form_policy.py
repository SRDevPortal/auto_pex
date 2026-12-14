"""Local acceptance coverage for Bharat's prescription/scan-to-invoice separation."""

import copy
import json
from pathlib import Path
from unittest.mock import MagicMock, patch

import frappe
from jinja2.sandbox import SandboxedEnvironment

from auto_pex.ai import history, prescriptions, provider, workflow
from auto_pex.ai import test_followup as fixtures
from auto_pex.ai.form_policy import current_order
from auto_pex.ai.print_formats import patch_directions
from auto_pex.ai.schema import (
	ProposalValidationError,
	encounter_snapshot,
	fingerprint,
	without_dispensing_quantity,
)
from auto_pex.ai.test_followup import Base, Doc, catalog, context, proposal


def case(form="Cream", order=""):
	name = {"Cream": "Le Cream 30 gm", "Syrup": "AL-KF (SYRUP) 125ML", "Drops": "AB-01 (DROPS) 30ML"}[form]
	dosage = {"Cream": "3 UNIT", "Syrup": "2 UNIT", "Drops": "1-0-1"}[form]
	directions = {
		"Cream": "Apply once a day",
		"Syrup": "1 Teaspoon twice a day",
		"Drops": "10 drops in water after food",
	}[form]
	value, permitted, clinical = proposal(), catalog(), context()
	row = value["items"][0]
	row.update(
		medication=name,
		dosage=dosage,
		dosage_form=form,
		instruction=directions,
		dispensing_quantity=0,
		dispensing_uom="",
		source_ids=["CURRENT", "PREV-1"],
	)
	permitted["medications"][0].update(medication=name, dosage_form=form)
	permitted.update(
		dosages=["1 UNIT", "2 UNIT", "3 UNIT", "1-0-1"], dosage_forms=["Cream", "Syrup", "Drops"]
	)
	permitted["dosage_definitions"] = [{"name": d, "schedule": []} for d in permitted["dosages"]]
	clinical["current"]["notes"]["sr_notes"] = order
	clinical["previous"][0]["prescriptions"] = [copy.deepcopy(row)]
	return value, permitted, clinical


class BharatFormTests(Base):
	def validate(self, value, permitted, clinical):
		prescriptions.validate_complete(value, permitted, {"CURRENT", "PREV-1"}, 20, clinical)

	def test_routine_cream_and_syrup_pass_without_administration_schedule(self):
		for form in ("Cream", "Syrup"):
			value, permitted, clinical = case(form)
			self.assertEqual(
				prescriptions.validate_for_review(value, permitted, {"CURRENT", "PREV-1"}, 20, clinical),
				(without_dispensing_quantity(value), []),
			)
			self.validate(value, permitted, clinical)

	def test_optional_dispensing_fields_and_invalid_values(self):
		for quantity in (None, "", 0):
			value, permitted, clinical = case()
			value["items"][0]["dispensing_quantity"] = quantity
			self.validate(value, permitted, clinical)
		value, permitted, clinical = case()
		del value["items"][0]["dispensing_quantity"]
		del value["items"][0]["dispensing_uom"]
		self.validate(value, permitted, clinical)
		for invalid in (-1, float("nan"), float("inf"), True, "two"):
			value["items"][0]["dispensing_quantity"] = invalid
			self.validate(value, permitted, clinical)

	def test_only_cream_override_and_only_supported_syrup(self):
		for form, order in (
			("Cream", "Send only 2 pieces of Le Cream"),
			("Syrup", "Add Only 2 units of Syrup\nStaff\n3:25 pm"),
		):
			value, permitted, clinical = case(form, order)
			original = copy.deepcopy(value)
			value["items"].append({**value["items"][0], "medication": "UNRELATED"})
			prepared, audit = prescriptions.prepare_proposal(value, permitted, clinical)
			self.assertEqual(len(prepared["items"]), 1)
			self.assertEqual(prepared["items"][0]["dosage"], "2 UNIT")
			self.assertEqual(prepared["items"][0]["instruction"], original["items"][0]["instruction"])
			self.assertTrue(any(a["field"] == "items" for a in audit))
			self.validate(prepared, permitted, clinical)
			self.assertEqual(len(value["items"]), 2)  # Raw response remains intact.
			with self.assertRaisesRegex(ProposalValidationError, "exclusive current order"):
				self.validate(value, permitted, clinical)  # Approval must reject a re-added row.

	def test_generic_syrup_uses_prescription_support_not_full_catalog(self):
		value, permitted, clinical = case("Syrup", "Add Only 2 units of Syrup")
		permitted["medications"].append({**permitted["medications"][0], "medication": "OTHER SYRUP"})
		self.assertEqual(
			current_order(clinical, permitted)["targets"], [{"medication": "AL-KF (SYRUP) 125ML", "count": 2}]
		)
		clinical["previous"][0]["prescriptions"].append({**value["items"][0], "medication": "OTHER SYRUP"})
		self.assertTrue(current_order(clinical, permitted)["issues"])
		with self.assertRaisesRegex(ProposalValidationError, "one supported medicine"):
			self.validate(value, permitted, clinical)

	def test_exclusive_order_ambiguity_conflicts_and_invalid_counts_are_blocked(self):
		for order in (
			"Send only Le Cream",
			"Send only 0 pieces of Le Cream",
			"Send only 9999999999999 pieces of Le Cream",
			"Send only 2 pieces of Unknown",
			"Send only 2 pieces of Le Cream\nSend 3 pieces of Le Cream",
		):
			value, permitted, clinical = case("Cream", order)
			self.assertTrue(current_order(clinical, permitted)["issues"], order)
			with self.assertRaises(ProposalValidationError):
				self.validate(value, permitted, clinical)

	def test_latest_tied_plan_and_historical_only_orders_do_not_select_arbitrarily(self):
		value, permitted, clinical = case("Syrup", "Add Only 2 units of Syrup")
		clinical["previous"].append({**clinical["previous"][0], "id": "OTHER"})
		self.assertTrue(current_order(clinical, permitted)["issues"])
		clinical["current"]["notes"]["sr_notes"] = ""
		clinical["previous"][0]["notes"] = {"sr_notes": "Add Only 2 units of Syrup"}
		self.assertFalse(current_order(clinical, permitted)["exclusive"])

	def test_defaults_override_legacy_pack_values_but_never_strength(self):
		for form, expected in (("Cream", "3 UNIT"), ("Syrup", "2 UNIT")):
			value, permitted, clinical = case(form)
			value["items"][0]["dosage"] = "1 UNIT"
			masters = copy.deepcopy(permitted)
			prepared, _ = prescriptions.prepare_proposal(value, permitted, clinical)
			self.assertEqual(prepared["items"][0]["dosage"], expected)
			self.assertEqual(permitted, masters)
			permitted["dosages"].remove(expected)
			prepared, _ = prescriptions.prepare_proposal(value, permitted, clinical)
			with self.assertRaises(ProposalValidationError):
				self.validate(prepared, permitted, clinical)

	def test_equivalent_pack_label_and_named_current_override_are_preserved(self):
		value, permitted, clinical = case("Cream")
		permitted["dosages"].append("3 UNITS")
		value["items"][0]["dosage"] = "3 UNITS"
		prepared, _ = prescriptions.prepare_proposal(value, permitted, clinical)
		self.assertEqual(prepared["items"][0]["dosage"], "3 UNITS")
		clinical["current"]["notes"]["sr_notes"] = "Send Le Cream - 2 PCS"
		prepared, _ = prescriptions.prepare_proposal(value, permitted, clinical)
		self.assertEqual(prepared["items"][0]["dosage"], "2 UNIT")
		self.validate(prepared, permitted, clinical)
		clinical["current"]["notes"]["sr_notes"] = "Send only two pieces of Le Cream"
		prepared, _ = prescriptions.prepare_proposal(value, permitted, clinical)
		self.assertEqual(prepared["items"][0]["dosage"], "2 UNIT")
		self.validate(prepared, permitted, clinical)

	def test_pack_order_does_not_authorize_new_administration_directions(self):
		value, permitted, clinical = case("Syrup", "Add Only 2 units of Syrup")
		value["items"][0]["instruction"] = "Invented directions"
		with self.assertRaisesRegex(ProposalValidationError, "authorized administration"):
			self.validate(value, permitted, clinical)
		for instruction in ("", "Apply once a day and twice a day"):
			value, permitted, clinical = case()
			value["items"][0]["instruction"] = instruction
			with self.assertRaisesRegex(ProposalValidationError, "instruction"):
				self.validate(value, permitted, clinical)

	def test_drops_keep_schedule_directions_and_one_pack_with_blank_quantity(self):
		value, permitted, clinical = case("Drops", "REPEAT LAST PRESCRIPTION")
		value["items"][0]["dispensing_quantity"] = None
		before = copy.deepcopy(value)
		prepared, _ = prescriptions.prepare_proposal(value, permitted, clinical)
		self.assertEqual(prepared, without_dispensing_quantity(before))
		self.validate(prepared, permitted, clinical)
		value["items"][0]["dispensing_quantity"] = 2
		self.validate(value, permitted, clinical)
		value["items"][0].update(dispensing_quantity=None, dosage="1 UNIT")
		with self.assertRaisesRegex(ProposalValidationError, "unchanged repeat"):
			self.validate(value, permitted, clinical)

	def test_form_cannot_be_spoofed_and_non_pack_form_still_checks_schedule(self):
		value, permitted, clinical = case("Drops")
		value["items"][0].update(dosage_form="Syrup", instruction="Take twice a day")
		with self.assertRaisesRegex(ProposalValidationError, "schedule is empty"):
			self.validate(value, permitted, clinical)

	def test_approval_and_print_preserve_forms_strength_and_scanned_order_items(self):
		for form in ("Cream", "Syrup", "Drops"):
			value, permitted, clinical = case(form)
			row = value["items"][0]
			row["dispensing_quantity"] = {"Cream": 0, "Syrup": "", "Drops": None}[form]
			doc, config, _, draft = fixtures.WorkflowTests.make_review(self)
			doc.sr_ayurvedic_practitioner_name = "Synthetic Doctor"
			doc.sr_pe_order_items = [Doc(sr_item_code="SCANNED", sr_item_qty=7)]
			draft.input_hash = fingerprint(encounter_snapshot(doc))
			draft.context_hash = workflow.context_hash(clinical, permitted)
			draft.original_response = json.dumps(value)
			draft.items = [Doc(**{**row, "source_ids": json.dumps(row["source_ids"])})]
			self.db.get_value.return_value = "PRACTITIONER"
			kinds = []

			def get_doc(kind, *args, **kwargs):
				kinds.append(kind)
				return doc if kind == "Patient Encounter" else draft

			with (
				patch.object(workflow, "_review_document", return_value=draft),
				patch.object(workflow, "get_settings", return_value=config),
				patch.object(history, "fetch_history", return_value=clinical),
				patch.object(history, "medication_catalog", return_value=permitted),
				patch.object(frappe, "get_meta", return_value=MagicMock()),
				patch.object(workflow, "now_datetime", return_value="now"),
				patch.object(frappe, "get_doc", side_effect=get_doc),
			):
				self.assertEqual(workflow.approve_draft("DRAFT", "v1")["status"], "Approved")
			applied = doc.drug_prescription[0]
			self.assertEqual(applied["dosage"], row["dosage"])
			self.assertEqual(applied["comment"], row["instruction"])
			self.assertEqual(applied["strength"], permitted["medications"][0]["strength"])
			self.assertEqual(applied["strength_uom"], permitted["medications"][0]["strength_uom"])
			self.assertNotIn("auto_pex_dispensing_quantity", applied)
			self.assertEqual(doc.sr_pe_order_items[0].sr_item_qty, 7)
			self.assertNotIn("Sales Invoice", kinds)
			self.assertNotIn("Medication", kinds)
			self.assertEqual(draft.reviewed_practitioner, "PRACTITIONER")
			template = Path(__file__).parents[1] / "tests/fixtures/bharat_prescription_original.html"
			html = SandboxedEnvironment().from_string(patch_directions(template.read_text())).render(doc=doc)
			self.assertIn(row["dosage"], html)
			self.assertIn(row["instruction"], html)

	def test_generation_saves_only_requested_syrup_and_leaves_billing_items_untouched(self):
		value, permitted, clinical = case("Syrup", "Add Only 2 units of Syrup")
		# Reproduce the saved failure: extra medicines and only the current-order citation.
		value["items"][0]["source_ids"] = ["CURRENT"]
		value["items"].append({**value["items"][0], "medication": "UNRELATED"})
		doc, config, _, draft = fixtures.WorkflowTests.make_review(self)
		doc.sr_pe_order_items = [Doc(sr_item_code="SCANNED", sr_item_qty=7)]
		draft.input_hash = fingerprint(encounter_snapshot(doc))
		draft.status, draft.requested_by = "Queued", "reviewer"
		draft.context_hash = workflow.context_hash(clinical, permitted)
		draft.items = []
		stored = copy.deepcopy(draft)

		def persist(record):
			nonlocal stored
			stored = copy.deepcopy(record)

		kinds = []

		def get_doc(kind, *args, **kwargs):
			kinds.append(kind)
			return doc if kind == "Patient Encounter" else copy.deepcopy(stored)

		with (
			patch.object(frappe, "set_user"),
			patch.object(frappe, "cache", MagicMock()),
			patch.object(frappe, "get_doc", side_effect=get_doc),
			patch.object(workflow, "check_reviewer"),
			patch.object(workflow, "get_settings", return_value=config),
			patch.object(workflow, "_persist", side_effect=persist),
			patch.object(history, "fetch_history", side_effect=lambda *a, **kw: copy.deepcopy(clinical)),
			patch.object(history, "medication_catalog", return_value=permitted),
			patch.object(provider, "generate", return_value=(value, "TEST", {})),
		):
			workflow.generate_draft("DRAFT")
		self.assertEqual(stored.status, "Ready", stored.get("failure_reason"))
		self.assertEqual(len(stored.items), 1)
		self.assertEqual(stored.items[0]["medication"], "AL-KF (SYRUP) 125ML")
		self.assertEqual(stored.items[0]["dosage"], "2 UNIT")
		self.assertEqual(stored.items[0]["instruction"], "1 Teaspoon twice a day")
		self.assertIn("PREV-1", json.loads(stored.items[0]["source_ids"]))
		self.assertEqual(len(json.loads(stored.original_response)["items"]), 2)
		self.assertFalse(stored.warnings)
		self.assertIsNone(doc.get("drug_prescription"))
		self.assertEqual(doc.sr_pe_order_items[0].sr_item_qty, 7)
		self.assertNotIn("Sales Invoice", kinds)

	def test_provider_contract_includes_resolved_order_even_with_custom_prompt(self):
		value, permitted, clinical = case("Syrup", "Add Only 2 units of Syrup")
		_, config, _, _ = fixtures.WorkflowTests.make_review(self)
		config.draft_prompt = "Old configurable guidance requiring quantities"
		result = {
			"status": "completed",
			"output": [{"type": "message", "content": [{"type": "output_text", "text": json.dumps(value)}]}],
		}
		with patch.object(provider, "request_json", return_value=result) as request:
			provider.generate(clinical, permitted, config)
		payload = request.call_args.kwargs["json"]
		self.assertTrue(json.loads(payload["input"])["current_pack_order"]["exclusive"])
		self.assertTrue(payload["instructions"].endswith(provider.DRAFT_CONTRACT))
