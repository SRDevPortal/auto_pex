"""Bharat worker and approval acceptance mocks. No real doctor sessions or ERP writes."""

import copy
import json
from unittest.mock import MagicMock, patch

import frappe

from auto_pex.ai import history, prescriptions, provider, workflow
from auto_pex.ai import test_followup as fixtures
from auto_pex.ai.schema import DraftError
from auto_pex.ai.test_followup import Base, Doc
from auto_pex.ai.test_form_policy import case


class BharatAcceptanceTests(Base):
	def worker_catalog(self, size, blocked_history=False, configuration=None):
		doc, config, clinical, draft = fixtures.WorkflowTests.make_review(self)
		for key, value in (configuration or {}).items():
			setattr(config, key, value)
		config.additional_medications = "\n".join(f"EXTRA-{i}" for i in range(size - 1))
		if blocked_history:
			config.medication_rules = json.dumps({"RETIRED WITHOUT ITEM": {"blocked": True}})
			clinical["previous"][0]["prescriptions"].append(
				{
					**clinical["previous"][0]["prescriptions"][0],
					"medication": "RETIRED WITHOUT ITEM",
					"drug_code": "",
				}
			)
		draft.settings_hash = workflow.config_hash(config)
		draft.status, draft.requested_by, draft.items = "Queued", "reviewer", []
		loaded = []

		def get_doc(kind, name, **kwargs):
			if kind == "Patient Encounter":
				return doc
			if kind == workflow.DRAFT:
				return draft
			if kind == "Medication":
				loaded.append(name)
				if name == "RETIRED WITHOUT ITEM":
					raise AssertionError("Blocked historical master must not be loaded")
				return Doc(
					name=name,
					medication_class="Ayurvedic Medicine",
					dosage_form="FORM-1",
					strength=10,
					strength_uom="mg",
					linked_items=[Doc(item="ITEM-1")],
					check_permission=MagicMock(),
				)
			if kind == "Prescription Dosage":
				return Doc(name=name, dosage_strength=[], check_permission=MagicMock())
			if kind == "Prescription Duration":
				return Doc(name=name, number=30, period="Day", check_permission=MagicMock())
			raise AssertionError(f"Unexpected access to {kind}")

		def get_list(kind, **kwargs):
			return {
				"Prescription Dosage": ["DOSAGE-1"],
				"Prescription Duration": ["PERIOD-1"],
				"Dosage Form": ["FORM-1"],
			}[kind]

		with (
			patch.object(frappe, "get_doc", side_effect=get_doc),
			patch.object(frappe, "get_list", side_effect=get_list),
			patch.object(frappe, "set_user"),
			patch.object(frappe, "cache", MagicMock()),
			patch.object(history, "_linked_item_uoms", return_value=["Nos"]),
			patch.object(history, "fetch_history", side_effect=lambda *a, **kw: copy.deepcopy(clinical)),
			patch.object(workflow, "get_settings", return_value=config),
			patch.object(workflow, "check_reviewer"),
			patch.object(provider, "generate", return_value=(fixtures.proposal(), "MOCK", {})) as generate,
		):
			workflow.generate_draft("DRAFT")
		self.assertIsNone(doc.get("drug_prescription"))
		return draft, generate, loaded

	def test_worker_accepts_150_and_rejects_151_before_provider_call(self):
		for size in (150, 151):
			with self.subTest(size=size):
				draft, generate, _ = self.worker_catalog(size)
				if size == 150:
					self.assertEqual(draft.status, "Ready", draft.get("failure_reason"))
					self.assertEqual(len(json.loads(draft.catalog_json)["medications"]), 150)
					self.assertEqual(len(generate.call_args.args[1]["medications"]), 150)
					generate.assert_called_once()
				else:
					self.assertEqual(draft.status, "Failed")
					self.assertIn("exceeds 150 medications", draft.failure_reason)
					self.assertIn("catalog_validation", draft.failure_reason)
					generate.assert_not_called()
					self.assertEqual(draft.items, [])

	def test_blocked_history_without_item_does_not_stop_unrelated_order_or_use_limit(self):
		draft, generate, loaded = self.worker_catalog(150, blocked_history=True)
		self.assertEqual(draft.status, "Ready", draft.get("failure_reason"))
		self.assertNotIn("RETIRED WITHOUT ITEM", loaded)
		catalog = json.loads(draft.catalog_json)
		self.assertEqual(len(catalog["medications"]), 150)
		self.assertNotIn("RETIRED WITHOUT ITEM", [m["medication"] for m in catalog["medications"]])
		generate.assert_called_once()

	def test_configured_catalog_limit_controls_real_worker(self):
		for maximum, size, accepted in ((2, 2, True), (2, 3, False), (151, 151, True), (151, 152, False)):
			with self.subTest(maximum=maximum, size=size):
				draft, generate, _ = self.worker_catalog(
					size, configuration={"max_catalog_medications": maximum}
				)
				self.assertEqual(draft.status, "Ready" if accepted else "Failed", draft.get("failure_reason"))
				if accepted:
					self.assertEqual(len(generate.call_args.args[1]["medications"]), size)
					self.assertEqual(json.loads(draft.configuration_json)["catalog_limit"], maximum)
				else:
					self.assertIn(f"exceeds {maximum} medications", draft.failure_reason)
					generate.assert_not_called()

	def test_mock_jayshree_approves_syrup_and_cream_once_to_prx_ready_without_invoice(self):
		for quantity in (None, 0, 23):
			with self.subTest(dispensing_quantity=quantity):
				raw, catalog, clinical = case("Syrup")
				cream, cream_catalog, _ = case("Cream")
				raw["items"].extend(cream["items"])
				catalog["medications"].extend(cream_catalog["medications"])
				catalog["dosages"].extend(cream_catalog["dosages"])
				catalog["dosage_forms"].extend(cream_catalog["dosage_forms"])
				for row in raw["items"]:
					row.update(dispensing_quantity=quantity, dispensing_uom="")
				clinical["previous"][0]["prescriptions"] = copy.deepcopy(raw["items"])
				prepared, _ = prescriptions.prepare_proposal(raw, catalog, clinical)
				doc, config, _, draft = fixtures.WorkflowTests.make_review(self)
				config.approved_status = "Prx Ready"
				draft.settings_hash = workflow.config_hash(config)
				draft.context_hash = workflow.context_hash(clinical, catalog)
				draft.original_response = json.dumps(prepared)
				draft.items = [
					Doc(**{**r, "source_ids": json.dumps(r["source_ids"])}) for r in prepared["items"]
				]
				draft.check_permission = MagicMock()
				frappe.session.user = "mock-jayshree"

				def get_value(kind, *args, **kwargs):
					if kind == "User":
						return 1
					if kind == "Healthcare Practitioner":
						return "Dr. Jayshree (mock)"
					raise AssertionError(f"Unexpected database access: {kind}")

				def get_doc(kind, *args, **kwargs):
					if kind == "Patient Encounter":
						return doc
					if kind == workflow.DRAFT:
						return draft
					raise AssertionError(f"Unexpected document access: {kind}")  # Includes any invoice.

				with (
					patch.object(frappe, "get_roles", return_value=[workflow.ROLE]),
					patch.object(self.db, "get_value", side_effect=get_value),
					patch.object(frappe, "get_doc", side_effect=get_doc),
					patch.object(
						frappe,
						"get_meta",
						return_value=MagicMock(
							has_field=lambda field: field != "auto_pex_dispensing_quantity"
						),
					),
					patch.object(workflow, "now_datetime", return_value="mock-now"),
					patch.object(workflow, "get_settings", return_value=config),
					patch.object(history, "fetch_history", return_value=clinical),
					patch.object(history, "medication_catalog", return_value=catalog),
				):
					self.assertEqual(workflow.approve_draft("DRAFT", "v1")["status"], "Approved")
					with self.assertRaisesRegex(DraftError, "current reviewable"):
						workflow.approve_draft("DRAFT", "v1")
				self.assertEqual(doc.sr_encounter_status, "Prx Ready")
				self.assertEqual(len(doc.drug_prescription), 2)
				self.assertEqual([r["dosage"] for r in doc.drug_prescription], ["2 UNIT", "3 UNIT"])
				self.assertEqual(
					[r["comment"] for r in doc.drug_prescription],
					[r["instruction"] for r in prepared["items"]],
				)
				self.assertTrue(
					all(
						"auto_pex_dispensing_quantity" not in r and r["auto_pex_dispensing_uom"] == ""
						for r in doc.drug_prescription
					)
				)
				self.assertEqual(draft.reviewed_practitioner, "Dr. Jayshree (mock)")
				doc.save.assert_called_once()
