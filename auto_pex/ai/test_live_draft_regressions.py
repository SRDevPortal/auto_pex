"""Synthetic regressions for the reported live draft failures; no remote writes."""

import copy
import json
from unittest.mock import patch

import frappe

from auto_pex.ai import history, prescriptions, provider, workflow
from auto_pex.ai import test_followup as fixtures
from auto_pex.ai.form_policy import form_issues
from auto_pex.ai.repeat import repeat_baseline
from auto_pex.ai.schema import ProposalValidationError
from auto_pex.ai.settings_policy import default_prescription_policy
from auto_pex.ai.test_followup import Base, Doc
from auto_pex.ai.test_form_policy import case


def mixed_history():
	raw, catalog, clinical = case("Drops", "REPEAT DONE")
	row = raw["items"][0]
	row.update(dispensing_quantity=1, dispensing_uom="Nos")
	march = clinical["previous"][0]
	march.update(id="HLC-ENC-MARCH", date="2026-03-26", docstatus=0, prescriptions=[copy.deepcopy(row)])
	may = copy.deepcopy(march)
	may.update(id="HLC-ENC-MAY", date="2026-05-01", docstatus=1)
	may["prescriptions"][0]["medication"] = "OTHER MEDICINE"
	clinical["previous"].append(may)
	row["source_ids"] = [march["id"]]
	return raw, catalog, clinical


class LiveDraftRegressionTests(Base):
	def test_repeat_done_requires_a_choice_instead_of_copying_unsubmitted_history(self):
		raw, catalog, clinical = mixed_history()
		baseline = repeat_baseline(clinical)
		self.assertEqual(baseline["mode"], "unresolved_repeat")
		self.assertIsNone(baseline["source_id"])
		self.assertEqual(baseline["issues"][0]["allowed_values"], ["HLC-ENC-MAY"])
		review, issues = prescriptions.validate_for_review(
			raw, catalog, history.source_ids(clinical), 20, clinical
		)
		self.assertEqual(review["outcome"], "unable_to_draft")
		self.assertEqual(review["items"], [])
		self.assertTrue(any(i["field"] == "repeat_baseline" for i in issues))

	def test_explicit_selection_rejects_unsubmitted_missing_and_conflicting_references(self):
		for reference in (
			"HLC-ENC-MARCH",
			"HLC-ENC-UNKNOWN",
			"HLC-ENC-MAY\nRepeat prescription HLC-ENC-MARCH",
		):
			_, _, clinical = mixed_history()
			clinical["current"]["instruction"] = "Repeat prescription " + reference
			self.assertTrue(repeat_baseline(clinical)["issues"])

	def test_selected_reference_is_stable_and_does_not_support_absent_medicine(self):
		raw, catalog, clinical = mixed_history()
		clinical["current"]["instruction"] = "Repeat prescription HLC-ENC-MAY"
		for retry in range(2):
			clinical["previous"].reverse()
			baseline = repeat_baseline(clinical)
			self.assertEqual(baseline["source_id"], "HLC-ENC-MAY")
			self.assertFalse(baseline["issues"])
			raw["items"][0]["source_ids"] = ["HLC-ENC-MARCH" if retry == 0 else "HLC-ENC-MAY"]
			with self.assertRaises(ProposalValidationError):
				prescriptions.validate_complete(raw, catalog, history.source_ids(clinical), 20, clinical)
			issues = prescriptions.collect_issues(raw, catalog, history.source_ids(clinical), 20, clinical)
			self.assertTrue(any(i["field"] == "medication" for i in issues))
			if retry:
				self.assertTrue(any("does not contain" in i["reason"] for i in issues))

	def test_copied_medication_id_uses_only_unique_verified_item(self):
		for variant in ("unique", "multiple", "blocked", "other_wrong_code"):
			raw, catalog, clinical = case("Drops")
			name, code = "BL-04 (DROP) 30 ML", "BL-04 (DROPS) 30ML"
			row = raw["items"][0]
			row.update(medication=name, drug_code=name)
			clinical["previous"][0]["prescriptions"] = [copy.deepcopy(row)]
			catalog["medications"][0].update(
				medication=name, drug_codes=[code], drug_code_uoms={code: ["Nos"]}
			)
			if variant == "multiple":
				catalog["medications"][0]["drug_codes"].append("SECOND-ITEM")
			elif variant == "blocked":
				catalog.setdefault("rules", {})[name] = {"blocked": True}
			elif variant == "other_wrong_code":
				row["drug_code"] = "UNRELATED-ITEM"
			prepared, changes = prescriptions.prepare_proposal(raw, catalog, clinical)
			if variant == "unique":
				self.assertEqual(prepared["items"][0]["drug_code"], code)
				self.assertTrue(any(c["field"] == "drug_code" for c in changes))
				prescriptions.validate_complete(prepared, catalog, {"CURRENT", "PREV-1"}, 20, clinical)
			else:
				self.assertEqual(prepared["items"][0]["drug_code"], row["drug_code"])
				with self.assertRaises(ProposalValidationError):
					prescriptions.validate_complete(prepared, catalog, {"CURRENT", "PREV-1"}, 20, clinical)
			self.assertEqual(raw["items"][0]["drug_code"], row["drug_code"])

	def test_exclusive_order_diagnostics_name_every_extra_medicine(self):
		raw, catalog, clinical = case("Syrup", "Add Only 2 units of Syrup")
		for name in ("AB-01", "A-SC", "ARSENIC ALBUM 36 30ML"):
			raw["items"].append({**raw["items"][0], "medication": name})
		issues = form_issues(raw, catalog, clinical)
		self.assertEqual(
			{i["medication"] for i in issues if "exclusive" in i["reason"]},
			{"AB-01", "A-SC", "ARSENIC ALBUM 36 30ML"},
		)
		prepared, _ = prescriptions.prepare_proposal(raw, catalog, clinical)
		self.assertEqual(len(prepared["items"]), 1)

	def test_accepted_generation_reconciles_prose_and_keeps_row_specific_directions(self):
		raw, catalog, clinical = case("Drops")
		row = raw["items"][0]
		row.update(instruction="7 drops in water", dispensing_quantity=1, dispensing_uom="Nos")
		other = {**row, "medication": "OTHER", "drug_code": "OTHER-ITEM", "instruction": "10 drops in water"}
		raw["items"].append(other)
		catalog["medications"].append(
			{
				**catalog["medications"][0],
				"medication": "OTHER",
				"drug_codes": ["OTHER-ITEM"],
				"drug_code_uoms": {"OTHER-ITEM": ["Nos"]},
			}
		)
		clinical["previous"][0]["prescriptions"] = copy.deepcopy(raw["items"])
		raw["instruction"] = "All medications should be taken as directed: 7 drops in water. Review progress."
		raw["summary"] = (
			"Repeat the supported medicines. Missing information regarding dispensing quantities has been flagged."
		)
		raw["warnings"] = [
			"Dispensing quantities for certain medications are unclear and need to be addressed by the clinician."
		]
		raw["missing_information"] = [
			"Dispensing quantity and unit of measure for all items must be confirmed before finalizing the prescription."
		]
		original = copy.deepcopy(raw)
		doc, config, _, draft = fixtures.WorkflowTests.make_review(self)
		draft.status, draft.requested_by, draft.items = "Queued", "reviewer", []
		stored = copy.deepcopy(draft)

		def persist(record):
			nonlocal stored
			stored = copy.deepcopy(record)

		with (
			patch.object(frappe, "set_user"),
			patch.object(frappe, "cache"),
			patch.object(
				frappe,
				"get_doc",
				side_effect=lambda kind, *a, **kw: doc
				if kind == "Patient Encounter"
				else copy.deepcopy(stored),
			),
			patch.object(workflow, "check_reviewer"),
			patch.object(workflow, "get_settings", return_value=config),
			patch.object(workflow, "_persist", side_effect=persist),
			patch.object(history, "fetch_history", side_effect=lambda *a, **kw: copy.deepcopy(clinical)),
			patch.object(history, "medication_catalog", return_value=catalog),
			patch.object(provider, "generate", return_value=(raw, "MOCK", {})),
		):
			workflow.generate_draft("DRAFT")
		self.assertEqual(stored.status, "Ready", stored.get("failure_reason"))
		self.assertFalse(stored.warnings)
		self.assertNotIn("7 drops", stored.instruction)
		self.assertNotIn("Missing", stored.summary)
		self.assertEqual([r["instruction"] for r in stored.items], ["7 drops in water", "10 drops in water"])
		self.assertEqual(json.loads(stored.original_response), original)
		stored.items = [Doc(**r) for r in stored.items]
		validated = workflow.proposal_from_draft(stored)
		prescriptions.validate_complete(validated, catalog, {"CURRENT", "PREV-1"}, 20, clinical)
		validated["instruction"] = "All medicines: 7 drops in water."
		with self.assertRaises(ProposalValidationError):
			prescriptions.validate_complete(validated, catalog, {"CURRENT", "PREV-1"}, 20, clinical)

	def test_unrelated_clinical_uncertainty_survives_text_preparation(self):
		raw, catalog, clinical = case("Drops")
		raw["warnings"] = [
			"Possible allergy requires confirmation.",
			"Confirm the patient's current administration dose.",
		]
		prepared, _ = prescriptions.prepare_proposal(raw, catalog, clinical)
		self.assertEqual(prepared["warnings"], raw["warnings"])

	def test_retired_dispensing_quantity_never_causes_missing_warnings(self):
		for quantity, expected_warning in ((None, False), (1, False)):
			raw, catalog, clinical = case("Drops")
			catalog["prescription_policy"] = default_prescription_policy()
			catalog["prescription_policy"]["dispensing_optional"] = False
			raw["items"][0].update(dispensing_quantity=quantity, dispensing_uom="Nos")
			raw["warnings"] = ["Dispensing quantities are unclear and need to be addressed by the clinician."]
			prepared, _ = prescriptions.prepare_proposal(raw, catalog, clinical)
			self.assertEqual(bool(prepared["warnings"]), expected_warning)
