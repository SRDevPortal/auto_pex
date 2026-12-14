"""Saved potency settings drive matching, prompts, audit and stale-draft checks."""

import copy
import json
from unittest.mock import patch

import frappe

from auto_pex.ai import pasted_catalog, prescriptions, provider, workflow
from auto_pex.ai.potency import is_historical_source, repeat_resolution
from auto_pex.ai.schema import DraftError, ProposalValidationError
from auto_pex.ai.settings_policy import potency_policy
from auto_pex.ai.test_followup import Base, settings
from auto_pex.ai.test_potency import potency_case
from auto_pex.patches import add_potency_policy


class PotencySettingsTests(Base):
	def test_disabled_rule_never_converts_or_approves_a_replacement(self):
		raw, catalog, clinical = potency_case("blocked", medicine="CAUSTICUM")
		catalog["repeat_potency_policy"] = potency_policy({"repeat_potency_enabled": 0})
		prepared, _ = prescriptions.prepare_proposal(raw, catalog, clinical)
		self.assertEqual(prepared["items"][0]["medication"], "CAUSTICUM 30 30ML")
		self.assertFalse(repeat_resolution(clinical, catalog)["replacements"])
		with self.assertRaises(ProposalValidationError):
			prescriptions.validate_complete(prepared, catalog, {"CURRENT", "PREV-1"}, 20, clinical)
		prepared["items"][0].update(medication="CAUSTICUM 36 30ML", drug_code="ITEM-36", dispensing_uom="Nos")
		with self.assertRaises(ProposalValidationError):
			prescriptions.validate_complete(prepared, catalog, {"CURRENT", "PREV-1"}, 20, clinical)

	def test_custom_pair_applies_to_preparation_validation_and_explicit_requests(self):
		raw, catalog, clinical = potency_case(medicine="CAUSTICUM")
		old, new = "CAUSTICUM 6 30ML", "CAUSTICUM 12 30ML"
		raw["items"][0]["medication"] = old
		clinical["previous"][0]["prescriptions"] = copy.deepcopy(raw["items"])
		catalog["medications"][0]["medication"] = old
		catalog["medications"][1].update(medication=new, generic_name=new)
		catalog["allowed_medications"] = [new]
		catalog["repeat_potency_policy"] = potency_policy(
			{"repeat_potency_source_potency": 6, "repeat_potency_replacement_potency": 12}
		)
		prepared, _ = prescriptions.prepare_proposal(raw, catalog, clinical)
		self.assertEqual(prepared["items"][0]["medication"], new)
		self.assertEqual(
			prepared["items"][0]["drug_code"], "ITEM-36"
		)  # Exact Item ID, never a potency-derived name.
		prescriptions.validate_complete(prepared, catalog, {"CURRENT", "PREV-1"}, 20, clinical)
		self.assertEqual(clinical["previous"][0]["prescriptions"][0]["medication"], old)
		clinical["current"]["notes"]["sr_notes"] = "Continue CAUSTICUM 6"
		review, issues = prescriptions.validate_for_review(
			prepared, catalog, {"CURRENT", "PREV-1"}, 20, clinical
		)
		self.assertEqual(review["outcome"], "unable_to_draft")
		self.assertTrue(any("potency 6" in i["reason"] for i in issues))

	def test_configured_target_does_not_fall_back_to_the_old_hardcoded_target(self):
		raw, catalog, clinical = potency_case()
		catalog["repeat_potency_policy"] = potency_policy({"repeat_potency_replacement_potency": 200})
		prepared, _ = prescriptions.prepare_proposal(raw, catalog, clinical)
		review, issues = prescriptions.validate_for_review(
			prepared, catalog, {"CURRENT", "PREV-1"}, 20, clinical
		)
		self.assertEqual(review["outcome"], "unable_to_draft")
		self.assertTrue(any("200-potency" in i["reason"] for i in issues))

	def test_settings_affect_hash_audit_and_authoritative_prompt(self):
		config = settings()
		before = workflow.config_hash(config)
		for field, value in (("enabled", 0), ("source_potency", 6), ("replacement_potency", 200)):
			changed = copy.deepcopy(config)
			setattr(changed, f"repeat_potency_{field}", value)
			self.assertNotEqual(workflow.config_hash(changed), before)
			self.assertEqual(
				json.loads(pasted_catalog.audit_configuration(changed, "test"))["repeat_potency_policy"],
				potency_policy(changed),
			)
			self.assertIn(provider.policy_instructions(changed), provider.instructions_for(changed))
			self.assertIn(
				f'"{field}": {str(bool(value)).lower() if field == "enabled" else value}',
				provider.policy_instructions(changed),
			)

	def test_invalid_potencies_and_enabled_values_are_rejected_on_save(self):
		for value in (0, -1, 1.5, True, "30", float("nan"), float("inf"), 2**31):
			for field in ("source_potency", "replacement_potency"):
				config = settings()
				setattr(config, f"repeat_potency_{field}", value)
				with self.assertRaises(DraftError):
					pasted_catalog.validate_settings_content(config)
		for changes in ({"repeat_potency_enabled": "yes"}, {"repeat_potency_replacement_potency": 30}):
			with self.assertRaises(DraftError):
				potency_policy(changes)

	def test_pack_size_is_not_the_source_potency(self):
		row = {"medication_class": "Homeopathic Medicine", "medication": "CAUSTICUM 36 30 ML"}
		self.assertFalse(is_historical_source(row, potency_policy({})))

	def test_migration_preserves_explicit_zero_and_custom_values(self):
		for stored in ([], [("0",)], [("200",)]):
			self.db.reset_mock()
			self.db.sql.return_value = stored
			with (
				patch.object(frappe, "get_single", return_value=settings()),
				patch.object(frappe, "clear_cache"),
			):
				add_potency_policy.execute()
			writes = [call.args[1] for call in self.db.set_single_value.call_args_list]
			self.assertEqual("repeat_potency_enabled" in writes, not stored)
			self.assertEqual("repeat_potency_source_potency" in writes, not stored)
			self.assertEqual("repeat_potency_replacement_potency" in writes, not stored)
