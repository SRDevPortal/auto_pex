"""Synthetic Bharat legacy rows; no database, external requests or patient records."""

import copy
import json
from unittest.mock import MagicMock, patch

import frappe

from auto_pex.ai import history, prescriptions, provider, reports, workflow
from auto_pex.ai import test_followup as followup
from auto_pex.ai.schema import (
	ITEM_SCHEMA,
	PROPOSAL_SCHEMA,
	DraftError,
	ProposalValidationError,
	encounter_snapshot,
	fingerprint,
	validate_proposal,
)
from auto_pex.ai.test_followup import Base, catalog, context, encounter, proposal, settings


def legacy_history():
	data = context()
	data["current"]["status"] = "Confirmed"
	old = data["previous"][0]
	row = copy.deepcopy(old["prescriptions"][0])
	row.pop("dispensing_uom")
	row.pop("dispensing_quantity")
	row.update(drug_code="", auto_pex_dispensing_uom="", auto_pex_dispensing_quantity=0)
	data["previous"] = [
		{
			**copy.deepcopy(old),
			"id": f"PREV-{index + 1}",
			"prescriptions": [copy.deepcopy(row)] if index < 33 else [],
		}
		for index in range(35)
	]
	return data


def full_catalog():
	result = catalog()
	medicine = result["medications"][0]
	result["medications"] = [
		{**medicine, "medication": f"MED-{index}", "drug_codes": [f"ITEM-{index}"]} for index in range(1, 112)
	]
	return result


class LegacyPrescriptionTests(Base):
	def test_every_missing_required_row_field_names_row_and_exact_field(self):
		for field in ITEM_SCHEMA["required"]:
			with self.subTest(field=field):
				value = proposal()
				value["items"].insert(0, {**copy.deepcopy(value["items"][0]), "medication": "MED-2"})
				del value["items"][1][field]
				with self.assertRaises(ProposalValidationError) as error:
					validate_proposal(value, {"PREV-1"})
				self.assertIn(f"Medication row 2, field {field}:", str(error.exception))
				self.assertIn(
					{"row": 2, "field": field, "reason": "required field is missing"}, error.exception.issues
				)

	def test_missing_proposal_fields_are_named_without_echoing_values(self):
		for field in PROPOSAL_SCHEMA["required"]:
			with self.subTest(field=field):
				value = proposal()
				del value[field]
				with self.assertRaisesRegex(ProposalValidationError, f"Proposal, field {field}:"):
					validate_proposal(value, {"PREV-1"})
		value = proposal()
		value["items"][0]["dosage"] = {"private-clinical-value": "secret"}
		value["items"][0]["private-extra-field"] = "secret"
		with self.assertRaises(ProposalValidationError) as error:
			validate_proposal(value, {"PREV-1"})
		self.assertNotIn("private", str(error.exception))
		self.assertNotIn("secret", str(error.exception))

	def test_blank_and_invalid_values_have_precise_diagnostics(self):
		for field, values in (
			("drug_code", ["", " ", None]),
			("dispensing_uom", ["", " ", None]),
			("dispensing_quantity", [0, -1, float("nan"), float("inf"), True, "30", None]),
		):
			for invalid in values:
				with self.subTest(field=field, value=invalid):
					value = proposal()
					value["items"][0][field] = invalid
					with self.assertRaisesRegex(ProposalValidationError, f"Medication row 1, field {field}:"):
						validate_proposal(value, {"PREV-1"})

	def test_catalog_errors_identify_all_affected_fields_and_rows(self):
		value = proposal()
		value["items"][0].update(
			drug_code="UNKNOWN",
			dispensing_uom="UNKNOWN",
			dosage="UNKNOWN",
			period="UNKNOWN",
			dosage_form="UNKNOWN",
		)
		with self.assertRaises(ProposalValidationError) as error:
			history.validate_catalog(value, catalog())
		self.assertEqual(
			{issue["field"] for issue in error.exception.issues},
			{"drug_code", "dosage", "period", "dosage_form"},
		)
		self.assertTrue(all(issue["row"] == 1 for issue in error.exception.issues))

	def test_history_aliases_preserve_evidence_and_zero_is_unknown(self):
		data = history.normalize_history(legacy_history(), encounter())
		original = copy.deepcopy(data)
		candidates = prescriptions.historical_candidates(data, full_catalog())
		self.assertEqual(len(candidates), 33)
		for row in candidates:
			self.assertEqual(row["drug_code"], "ITEM-1")
			self.assertIsNone(row["dispensing_quantity"])
			self.assertIsNone(row["dispensing_uom"])
			self.assertEqual(row["unresolved_fields"], ["dispensing_quantity", "dispensing_uom"])
		self.assertEqual(data, original)
		data["previous"][0]["prescriptions"][0].update(
			auto_pex_dispensing_quantity=42.5, auto_pex_dispensing_uom="ml"
		)
		candidate = prescriptions.historical_candidates(data, full_catalog())[0]
		self.assertEqual(candidate["dispensing_quantity"], 42.5)
		self.assertEqual(candidate["dispensing_uom"], "ml")
		self.assertEqual(candidate["value_sources"]["dispensing_uom"], "historical auto_pex_dispensing_uom")

	def test_drug_code_resolution_respects_ambiguity_mappings_and_rules(self):
		value = proposal()
		value["items"][0]["drug_code"] = ""
		for mode, expected in (
			("unique", "ITEM-1"),
			("ambiguous", ""),
			("mapping", "ITEM-2"),
			("rule", "ITEM-2"),
			("conflicting", ""),
			("blocked", ""),
			("wrong_class", ""),
		):
			with self.subTest(mode=mode):
				permitted = catalog()
				medicine = permitted["medications"][0]
				if mode != "unique":
					medicine["drug_codes"].append("ITEM-2")
				if mode in ("mapping", "conflicting"):
					medicine["pasted_knowledge"] = {"drug_code": "ITEM-2"}
				if mode in ("rule", "conflicting"):
					permitted["rules"] = {
						"MED-1": {"drug_codes": ["ITEM-1" if mode == "conflicting" else "ITEM-2"]}
					}
				if mode == "blocked":
					permitted["rules"] = {"MED-1": {"blocked": True}}
				if mode == "wrong_class":
					medicine["medication_class"] = "Homeopathic Medicine"
				prepared, changes = prescriptions.prepare_proposal(value, permitted)
				self.assertEqual(prepared["items"][0]["drug_code"], expected)
				self.assertEqual(bool(changes), bool(expected))
		self.assertEqual(value["items"][0]["drug_code"], "")
		value["items"][0]["drug_code"] = "REJECTED"
		prepared, changes = prescriptions.prepare_proposal(value, catalog())
		self.assertEqual(prepared["items"][0]["drug_code"], "REJECTED")
		self.assertEqual(changes, [])

	def test_unresolved_supply_never_masks_other_validation_errors(self):
		for field, invalid in (
			("rationale", ""),
			("source_ids", []),
			("drug_code", "UNKNOWN"),
			("dosage", "UNKNOWN"),
		):
			with self.subTest(field=field):
				value = proposal()
				del value["items"][0]["dispensing_uom"]
				value["items"][0]["dispensing_quantity"] = 0
				value["items"][0][field] = invalid
				with self.assertRaisesRegex(ProposalValidationError, f"field {field}:"):
					prescriptions.validate_for_review(value, catalog(), {"PREV-1"}, 20)
		value = proposal()
		value["items"][0]["dispensing_quantity"] = 0
		permitted = catalog()
		permitted["rules"] = {"MED-1": {"blocked": True}}
		with self.assertRaisesRegex(ProposalValidationError, "blocked"):
			prescriptions.validate_for_review(value, permitted, {"PREV-1"}, 20)

	def test_missing_supply_fields_use_review_without_placeholders(self):
		for field in ("dispensing_quantity", "dispensing_uom"):
			with self.subTest(field=field):
				value = proposal()
				del value["items"][0][field]
				result, issues = prescriptions.validate_for_review(value, catalog(), {"PREV-1"}, 20)
				validate_proposal(result, {"PREV-1"})
				self.assertEqual(result["outcome"], "unable_to_draft")
				self.assertEqual(result["items"], [])
				self.assertTrue(all(issue["field"] == field for issue in issues))
				self.assertIn("Reviewer input required", " ".join(result["missing_information"]))

	def test_synthetic_confirmed_repeat_generation_and_failed_response_survive_reload(self):
		for mode in ("unresolved", "approved_supply", "invalid_dosage"):
			with self.subTest(mode=mode):
				doc, config, _, initial = followup.WorkflowTests.make_review(self)
				doc.sr_encounter_status = config.eligible_status = "Confirmed"
				config.history_days, config.history_limit = 365, 100
				initial.expected_status = "Confirmed"
				initial.input_hash = fingerprint(encounter_snapshot(doc))
				initial.settings_hash = workflow.config_hash(config)
				initial.status, initial.requested_by = "Queued", "reviewer"
				initial.original_response, initial.items = "", []
				data = legacy_history()
				if mode == "approved_supply":
					doc.sr_notes = data["current"]["notes"]["sr_notes"] = (
						"Continue MED-1. Approved supply: total 30 Nos."
					)
					initial.input_hash = fingerprint(encounter_snapshot(doc))
				clinical = history.normalize_history(data, doc)
				clinical["attached_reports"] = []
				response = proposal()
				response["items"][0]["drug_code"] = ""
				if mode != "approved_supply":
					response["items"][0].update(dispensing_quantity=0, dispensing_uom="")
				if mode == "invalid_dosage":
					response["items"][0]["dosage"] = "INVALID"
				stored = copy.deepcopy(initial)

				def persist(draft):
					nonlocal stored
					stored = copy.deepcopy(draft)

				def get_doc(kind, *args, **kwargs):
					return doc if kind == "Patient Encounter" else copy.deepcopy(stored)

				with (
					patch.object(frappe, "set_user"),
					patch.object(frappe, "cache", MagicMock()),
					patch.object(frappe, "get_doc", side_effect=get_doc),
					patch.object(workflow, "check_reviewer"),
					patch.object(workflow, "get_settings", return_value=config),
					patch.object(workflow, "_persist", side_effect=persist),
					patch.object(
						history, "fetch_history", side_effect=lambda *a, **kw: copy.deepcopy(clinical)
					),
					patch.object(history, "medication_catalog", return_value=full_catalog()),
					patch.object(
						provider,
						"request_json",
						return_value={
							"status": "completed",
							"id": "TEST-RESPONSE",
							"usage": {"output_tokens": 123},
							"output": [
								{
									"type": "message",
									"content": [{"type": "output_text", "text": json.dumps(response)}],
								}
							],
						},
					) as request,
					patch.object(provider, "extract_report") as extract,
					patch.object(reports, "manifest", return_value=[]),
				):
					workflow.generate_draft("DRAFT")
					self.assertEqual(json.loads(stored.original_response), response)
					self.assertEqual(stored.response_id, "TEST-RESPONSE")
					self.assertEqual(json.loads(stored.usage_json), {"output_tokens": 123})
					extract.assert_not_called()
					payload = json.loads(request.call_args.kwargs["json"]["input"])
					self.assertEqual(len(payload["clinical_context"]["previous"]), 35)
					self.assertEqual(len(payload["catalog"]["medications"]), 111)
					self.assertEqual(len(payload["historical_prescription_candidates"]), 33)
					self.assertTrue(
						all(
							row["drug_code"] == "ITEM-1"
							and row["dispensing_quantity"] is None
							and row["dispensing_uom"] is None
							for row in payload["historical_prescription_candidates"]
						)
					)
					audit = json.loads(stored.context_json)["proposal_validation"]
					self.assertEqual(audit["proposal"]["items"][0]["drug_code"], "ITEM-1")
					self.assertEqual(
						audit["proposal"]["items"][0]["dispensing_quantity"],
						response["items"][0]["dispensing_quantity"],
					)
					if mode == "unresolved":
						self.assertEqual(stored.status, "Needs Review", stored.get("failure_reason"))
						self.assertEqual(stored.items, [])
						self.assertIn("field dispensing_quantity:", stored.warnings)
						self.assertIn("field dispensing_uom:", stored.warnings)
						self.assertEqual(doc.sr_encounter_status, "Confirmed")
						self.assertEqual(workflow.proposal_from_draft(stored)["outcome"], "unable_to_draft")
						stored.concerns_resolved, stored.review_notes = 1, "Reviewed"
						self.db.get_value.return_value = "PRACTITIONER"
						with (
							patch.object(workflow, "_review_document", return_value=stored),
							self.assertRaisesRegex(DraftError, "could not support a draft"),
						):
							workflow.approve_draft("DRAFT", "v1")
						doc.save.assert_not_called()
					elif mode == "approved_supply":
						self.assertEqual(stored.status, "Ready", stored.get("failure_reason"))
						self.assertEqual(stored.items[0]["drug_code"], "ITEM-1")
						self.assertEqual(stored.items[0]["dispensing_quantity"], 30)
						self.assertEqual(stored.items[0]["dispensing_uom"], "Nos")
					else:
						self.assertEqual(stored.status, "Failed")
						self.assertIn("field dosage:", stored.failure_reason)
						self.assertTrue(audit["issues"])
						doc.save.assert_not_called()
					self.assertIsNone(doc.get("drug_prescription"))

	def test_provider_prompt_requires_approved_supply_evidence(self):
		instructions = provider.instructions_for(settings())
		self.assertIn("auto_pex_dispensing_uom maps to dispensing_uom", instructions)
		self.assertIn("Never insert a placeholder quantity", instructions)
		self.assertIn("explicit\napproved prescribing rule", instructions)
