"""Saved form rules drive generation, review, approval and freshness consistently."""

import copy
import json
from unittest.mock import MagicMock, patch

import frappe

from auto_pex.ai import dosage, history, pasted_catalog, prescriptions, provider, workflow
from auto_pex.ai.schema import DraftError, ProposalValidationError
from auto_pex.ai.settings_policy import default_prescription_policy, prescription_policy
from auto_pex.ai.test_followup import Base, settings
from auto_pex.ai.test_form_policy import case
from auto_pex.patches import add_prescription_policy


def configured():
	config = settings()
	config.dispensing_optional = 1
	config.prescription_form_rules = default_prescription_policy()["form_rules"]
	return config


class PrescriptionPolicySettingsTests(Base):
	def test_saved_pack_count_reaches_generation_validation_prompt_and_audit(self):
		config = configured()
		config.prescription_form_rules[2]["default_packs"] = 5
		value, catalog, clinical = case("Cream")
		catalog["dosages"].append("5 UNIT")
		catalog["prescription_policy"] = prescription_policy(config)
		prepared, _ = prescriptions.prepare_proposal(value, catalog, clinical)
		self.assertEqual(prepared["items"][0]["dosage"], "5 UNIT")
		prescriptions.validate_complete(prepared, catalog, {"CURRENT", "PREV-1"}, 20, clinical)
		with self.assertRaisesRegex(ProposalValidationError, "5 UNIT"):
			prescriptions.validate_complete(value, catalog, {"CURRENT", "PREV-1"}, 20, clinical)
		instructions = provider.instructions_for(config)
		self.assertIn('"default_packs": 5', instructions)
		self.assertNotIn("default Dosage to 3 UNIT", instructions)
		audit = json.loads(pasted_catalog.audit_configuration(config, instructions))
		self.assertEqual(audit["prescription_policy"], catalog["prescription_policy"])

	def test_disabled_override_and_changed_schedule_pack_count_are_enforced(self):
		config = configured()
		config.prescription_form_rules[2]["allow_order_override"] = 0
		value, catalog, clinical = case("Cream", "Send only 2 pieces of Le Cream")
		catalog["prescription_policy"] = prescription_policy(config)
		with self.assertRaisesRegex(ProposalValidationError, "fixed pack count"):
			prescriptions.validate_complete(value, catalog, {"CURRENT", "PREV-1"}, 20, clinical)
		config.prescription_form_rules[0]["default_packs"] = 2
		value, catalog, clinical = case("Drops")
		catalog["prescription_policy"] = prescription_policy(config)
		value["items"][0]["dispensing_quantity"] = 2
		prescriptions.validate_complete(value, catalog, {"CURRENT", "PREV-1"}, 20, clinical)
		value["items"][0]["dispensing_quantity"] = 1
		prescriptions.validate_complete(value, catalog, {"CURRENT", "PREV-1"}, 20, clinical)

	def test_optional_checkbox_controls_review_and_approval(self):
		config = configured()
		value, catalog, clinical = case("Syrup")
		for optional in (1, 0):
			config.dispensing_optional = optional
			catalog["prescription_policy"] = prescription_policy(config)
			prepared, issues = prescriptions.validate_for_review(
				value, catalog, {"CURRENT", "PREV-1"}, 20, clinical
			)
			self.assertEqual(prepared["outcome"], "draft" if optional else "unable_to_draft")
			self.assertEqual(bool(issues), not optional)
			if not optional:
				with self.assertRaises(ProposalValidationError):
					prescriptions.validate_complete(value, catalog, {"CURRENT", "PREV-1"}, 20, clinical)
		value["items"][0].update(dispensing_quantity=2, dispensing_uom="Nos")
		prescriptions.validate_complete(value, catalog, {"CURRENT", "PREV-1"}, 20, clinical)

	def test_dosage_meaning_and_new_forms_are_driven_by_table(self):
		config = configured()
		config.prescription_form_rules[1]["dosage_meaning"] = "Administration Schedule"
		value, catalog, _ = case("Syrup")
		catalog["prescription_policy"] = prescription_policy(config)
		self.assertTrue(dosage.dosage_issues(value, catalog))
		config.prescription_form_rules = [
			{
				"dosage_form": "Lotion",
				"dosage_meaning": "Planned Packs",
				"default_packs": 3,
				"allow_order_override": 1,
			}
		]
		value, catalog, clinical = case("Cream")
		value["items"][0]["dosage_form"] = "Lotion"
		catalog["medications"][0]["dosage_form"] = "Lotion"
		catalog["dosage_forms"].append("Lotion")
		catalog["prescription_policy"] = prescription_policy(config)
		prescriptions.validate_complete(value, catalog, {"CURRENT", "PREV-1"}, 20, clinical)

	def test_all_policy_changes_invalidate_pending_drafts(self):
		config = configured()
		before = workflow.config_hash(config)
		for field, value in (
			("default_packs", 4),
			("dosage_meaning", "Administration Schedule"),
			("allow_order_override", 0),
			("dosage_form", "Lotion"),
		):
			changed = copy.deepcopy(config)
			changed.prescription_form_rules[2][field] = value
			self.assertNotEqual(workflow.config_hash(changed), before)
		config.dispensing_optional = 0
		self.assertNotEqual(workflow.config_hash(config), before)

	def test_invalid_and_duplicate_rows_fail_on_save(self):
		for invalid in (0, -1, 1.5, True, float("nan"), float("inf"), 2**31, 10**400):
			config = configured()
			config.prescription_form_rules[0]["default_packs"] = invalid
			with self.assertRaises(DraftError):
				pasted_catalog.validate_settings_content(config)
		config = configured()
		config.prescription_form_rules.append({**config.prescription_form_rules[0], "dosage_form": " drops "})
		with self.assertRaisesRegex(DraftError, "unique"):
			prescription_policy(config)
		config.prescription_form_rules = []
		self.assertEqual(prescription_policy(config)["form_rules"], [])

	def test_initializer_never_overwrites_saved_settings(self):
		config = configured()
		config.prescription_policy_initialized = 1
		with patch.object(frappe, "get_single", return_value=config):
			add_prescription_policy.execute()
		self.db.set_single_value.assert_not_called()

	def test_initializer_distinguishes_missing_checkbox_from_explicit_zero(self):
		for stored in ([], [("0",)]):
			self.db.reset_mock()
			self.db.sql.return_value = stored
			config = MagicMock()
			config.get.side_effect = lambda field: None
			with patch.object(frappe, "get_single", return_value=config), patch.object(frappe, "clear_cache"):
				add_prescription_policy.execute()
			self.assertEqual(config.append.call_count, 3)
			writes = [call.args for call in self.db.set_single_value.call_args_list]
			self.assertEqual(("Auto Pex AI Settings", "dispensing_optional", 1) in writes, not stored)
