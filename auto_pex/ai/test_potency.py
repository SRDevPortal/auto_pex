"""Synthetic tests of the explicit allowed-list potency rule; no clinical writes."""

import copy
import json
from unittest.mock import MagicMock, patch

import frappe

from auto_pex.ai import history, prescriptions, provider, workflow
from auto_pex.ai import test_followup as fixtures
from auto_pex.ai.potency import identity, repeat_resolution
from auto_pex.ai.schema import ProposalValidationError, encounter_snapshot, fingerprint
from auto_pex.ai.test_followup import Base, Doc
from auto_pex.ai.test_form_policy import case

OLD = "ARSENIC ALBUM 30 30ML"
NEW = "ARSENIC ALBUM 36 30ML"


def potency_case(mode="absent", order="Repeat last prescription", medicine="ARSENIC ALBUM"):
	old, new = f"{medicine} 30 30ML", f"{medicine} 36 30ML"
	value, catalog, clinical = case("Drops", order)
	row = value["items"][0]
	row.update(
		medication=old,
		medication_class="Homeopathic Medicine",
		drug_code="ITEM-30",
		dispensing_quantity=1,
		dispensing_uom="PCS",
	)
	clinical["previous"][0]["prescriptions"] = [copy.deepcopy(row)]
	medicine = catalog["medications"][0]
	medicine.update(
		medication=old,
		medication_class="Homeopathic Medicine",
		drug_codes=["ITEM-30"],
		drug_code_uoms={"ITEM-30": ["PCS"]},
		strength=30,
		strength_uom="PCS",
	)
	catalog["medications"].append(
		{
			**medicine,
			"medication": new,
			"generic_name": new,
			"drug_codes": ["ITEM-36"],
			"drug_code_uoms": {"ITEM-36": ["Nos"]},
		}
	)
	catalog["allowed_medications"] = [new] if mode == "absent" else [old, new]
	catalog["rules"] = {old: {"blocked": True}} if mode == "blocked" else {}
	return value, catalog, clinical


class PotencyTests(Base):
	def test_current_catalog_does_not_reallow_30_from_historical_records(self):
		_, _, clinical = potency_case()
		config = fixtures.settings()
		config.medicine_catalog = f"medication_id,formulation\n{NEW},Synthetic allowed medication\n"
		medicine = Doc(
			name=NEW,
			generic_name=NEW,
			medication_class="Homeopathic Medicine",
			dosage_form="Drops",
			strength=30,
			strength_uom="PCS",
			linked_items=[Doc(item="ITEM-36")],
			check_permission=MagicMock(),
		)
		with (
			patch.object(history, "validate_mapping", return_value=medicine),
			patch.object(history, "_linked_item_uoms", return_value=["Nos"]),
			patch.object(frappe, "get_list", return_value=[]),
			patch.object(frappe, "get_doc") as get_doc,
		):
			catalog = history.medication_catalog(clinical, config)
		get_doc.assert_not_called()  # Even a deleted/unusable old master cannot re-enter the allowed list.
		self.assertEqual(catalog["allowed_medications"], [NEW])
		self.assertEqual([m["medication"] for m in catalog["medications"]], [NEW])
		self.assertEqual(repeat_resolution(clinical, catalog)["replacements"][0]["drug_code"], "ITEM-36")

	def test_allowed_30_stays_30_even_when_36_exists(self):
		value, catalog, clinical = potency_case("allowed")
		prepared, _ = prescriptions.prepare_proposal(value, catalog, clinical)
		self.assertEqual(prepared["items"][0]["medication"], OLD)
		self.assertEqual(prepared["items"][0]["drug_code"], "ITEM-30")
		prescriptions.validate_complete(prepared, catalog, {"CURRENT", "PREV-1"}, 20, clinical)
		prepared["items"][0].update(medication=NEW, drug_code="ITEM-36", dispensing_uom="Nos")
		with self.assertRaises(ProposalValidationError):
			prescriptions.validate_complete(prepared, catalog, {"CURRENT", "PREV-1"}, 20, clinical)

	def test_absent_or_blocked_30_resolves_directly_and_preserves_history(self):
		for mode in ("absent", "blocked"):
			value, catalog, clinical = potency_case(mode)
			original = copy.deepcopy((value, catalog, clinical))
			prepared, _ = prescriptions.prepare_proposal(value, catalog, clinical)
			row = prepared["items"][0]
			self.assertEqual(
				(row["medication"], row["drug_code"], row["dispensing_uom"]), (NEW, "ITEM-36", "Nos")
			)
			self.assertEqual(row["dosage"], value["items"][0]["dosage"])
			self.assertEqual(row["instruction"], value["items"][0]["instruction"])
			self.assertEqual(prepared["warnings"], [])
			self.assertEqual(prepared["summary"], value["summary"])
			self.assertEqual(row["rationale"], value["items"][0]["rationale"])
			prescriptions.validate_complete(prepared, catalog, {"CURRENT", "PREV-1"}, 20, clinical)
			self.assertEqual((value, catalog, clinical), original)

	def test_named_continuation_uses_the_same_verified_rule(self):
		for order in ("Continue Arsenic Album", "Repeat ARSENIC ALBUM 30ML"):
			value, catalog, clinical = potency_case(order=order)
			if order.startswith("Continue"):
				prepared, _ = prescriptions.prepare_proposal(value, catalog, clinical)
				self.assertEqual(prepared["items"][0]["medication"], NEW)
				prescriptions.validate_complete(prepared, catalog, {"CURRENT", "PREV-1"}, 20, clinical)
			else:
				self.assertTrue(repeat_resolution(clinical, catalog)["issues"])

	def test_explicit_30_and_ambiguous_medicine_are_reviewable_not_approvable(self):
		for order in (
			"Repeat last prescription\nUse Arsenic Album 30",
			"Continue Arsenic",
			"Continue Arsenic Album 30",
		):
			value, catalog, clinical = potency_case(order=order)
			prepared, _ = prescriptions.prepare_proposal(value, catalog, clinical)
			result, issues = prescriptions.validate_for_review(
				prepared, catalog, {"CURRENT", "PREV-1"}, 20, clinical
			)
			self.assertEqual(result["outcome"], "unable_to_draft", order)
			self.assertEqual(result["items"], [])
			self.assertTrue(any(i["field"] == "potency" for i in issues))
			with self.assertRaises(ProposalValidationError):
				prescriptions.validate_complete(prepared, catalog, {"CURRENT", "PREV-1"}, 20, clinical)

	def test_no_fuzzy_identity_pack_change_or_strength_based_match(self):
		for changes in (
			{"medication": "ARSENICUM ALBUM 36 30ML"},
			{"medication": "ARSENIC ALBUM 36 60ML"},
			{"generic_name": "AMBIGUOUS MEDICINE"},
			{"dosage_form": "Syrup"},
			{"medication_class": "Ayurvedic Medicine"},
			{"medication": "OTHER REMEDY", "strength": 36},
		):
			_, catalog, clinical = potency_case()
			catalog["medications"][1].update(changes)
			catalog["allowed_medications"] = [catalog["medications"][1]["medication"]]
			self.assertTrue(repeat_resolution(clinical, catalog)["issues"], changes)
		self.assertIsNone(identity("ARSENIC ALBUM 30ML"))
		self.assertEqual(identity(NEW)["potency"], 36)

	def test_multiple_matches_blocked_target_and_ambiguous_item_require_review(self):
		for mode in ("duplicate", "blocked", "items", "no_item"):
			_, catalog, clinical = potency_case()
			medicine = catalog["medications"][1]
			if mode == "duplicate":
				catalog["medications"].append(
					{
						**medicine,
						"medication": "Arsenic Album 36 30 ML",
						"generic_name": "Arsenic Album 36 30 ML",
					}
				)
				catalog["allowed_medications"].append("Arsenic Album 36 30 ML")
			elif mode == "blocked":
				catalog["rules"][NEW] = {"blocked": True}
			elif mode == "items":
				medicine["drug_codes"].append("OTHER-ITEM")
			else:
				medicine["drug_codes"] = []
			self.assertTrue(repeat_resolution(clinical, catalog)["issues"], mode)

	def test_thirty_days_or_complaints_do_not_request_a_potency(self):
		_, catalog, clinical = potency_case(order="Repeat last prescription\nArsenic Album for 30 days")
		clinical["current"]["notes"]["sr_complaints"] = "30 years old"
		self.assertEqual(len(repeat_resolution(clinical, catalog)["replacements"]), 1)

	def test_syrup_only_excludes_both_potencies_even_with_explicit_repeat_text(self):
		value, catalog, clinical = potency_case(order="Add Only 2 units of Syrup")
		syrup, syrup_catalog, _ = case("Syrup")
		value["items"] += [copy.deepcopy(value["items"][0]), syrup["items"][0]]
		value["items"][1].update(medication=NEW, drug_code="ITEM-36")
		clinical["previous"][0]["prescriptions"].append(copy.deepcopy(syrup["items"][0]))
		catalog["medications"].extend(syrup_catalog["medications"])
		catalog["allowed_medications"].append(syrup["items"][0]["medication"])
		prepared, _ = prescriptions.prepare_proposal(value, catalog, clinical)
		self.assertEqual([r["medication"] for r in prepared["items"]], ["AL-KF (SYRUP) 125ML"])
		self.assertEqual(repeat_resolution(clinical, catalog)["replacements"], [])
		prescriptions.validate_complete(prepared, catalog, {"CURRENT", "PREV-1"}, 20, clinical)

	def test_approval_uses_36_master_and_linked_item_without_changing_older_record(self):
		value, catalog, clinical = potency_case("blocked")
		prepared, _ = prescriptions.prepare_proposal(value, catalog, clinical)
		original = copy.deepcopy(clinical)
		doc, config, _, draft = fixtures.WorkflowTests.make_review(self)
		draft.original_response = json.dumps(prepared)
		draft.context_hash = workflow.context_hash(clinical, catalog)
		draft.items = [
			Doc(**{**row, "source_ids": json.dumps(row["source_ids"])}) for row in prepared["items"]
		]
		self.db.get_value.return_value = "PRACTITIONER"
		with (
			patch.object(workflow, "_review_document", return_value=draft),
			patch.object(workflow, "get_settings", return_value=config),
			patch.object(history, "fetch_history", return_value=clinical),
			patch.object(history, "medication_catalog", return_value=catalog),
			patch.object(frappe, "get_meta", return_value=MagicMock()),
			patch.object(workflow, "now_datetime", return_value="now"),
			patch.object(
				frappe,
				"get_doc",
				side_effect=lambda kind, *a, **kw: doc if kind == "Patient Encounter" else draft,
			),
		):
			self.assertEqual(workflow.approve_draft("DRAFT", "v1")["status"], "Approved")
		self.assertEqual(doc.sr_homeopathy_drug_prescription[0]["medication"], NEW)
		self.assertEqual(doc.sr_homeopathy_drug_prescription[0]["drug_code"], "ITEM-36")
		self.assertEqual(doc.sr_homeopathy_drug_prescription[0]["strength"], 30)
		self.assertEqual(clinical, original)

	def test_generation_direct_36_and_review_required_statuses(self):
		for order, expected in (
			("Repeat last prescription", "Ready"),
			("Repeat last prescription\nUse Arsenic Album 30", "Needs Review"),
		):
			value, catalog, clinical = potency_case("blocked", order)
			doc, config, _, draft = fixtures.WorkflowTests.make_review(self)
			draft.status, draft.requested_by = "Queued", "reviewer"
			draft.items = []
			stored = copy.deepcopy(draft)

			def persist(record):
				nonlocal stored
				stored = copy.deepcopy(record)

			with (
				patch.object(frappe, "set_user"),
				patch.object(frappe, "cache", MagicMock()),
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
				patch.object(provider, "generate", return_value=(value, "TEST", {})),
			):
				workflow.generate_draft("DRAFT")
			self.assertEqual(stored.status, expected, stored.get("failure_reason"))
			self.assertEqual(
				json.loads(stored.context_json)["previous"][0]["prescriptions"][0]["medication"], OLD
			)
			if expected == "Ready":
				self.assertEqual(stored.items[0]["medication"], NEW)
				self.assertEqual(stored.items[0]["drug_code"], "ITEM-36")
				self.assertFalse(stored.warnings)
				self.assertEqual(stored.summary, value["summary"])
			else:
				self.assertEqual(stored.items, [])
				self.assertIn("explicitly requests potency 30", stored.warnings)
			self.assertIsNone(doc.get("sr_homeopathy_drug_prescription"))
