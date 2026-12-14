"""Settings guidance reaches requests; table defaults remain enforced and versioned."""

import json
from copy import deepcopy
from unittest.mock import patch

from auto_pex.ai import pasted_catalog, prescriptions, provider, workflow
from auto_pex.ai.schema import DraftError, ProposalValidationError
from auto_pex.ai.settings_policy import PROMPT_FIELDS, effective_rules
from auto_pex.ai.test_followup import Base, proposal, settings
from auto_pex.ai.test_quantity_overrides import case


def default_row():
	return {
		"medication": "A",
		"drug_code": "ITEM-A",
		"period": "PERIOD-1",
		"dispensing_quantity": 2.0,
		"dispensing_uom": "PCS",
	}


class SettingsPolicyTests(Base):
	def test_all_prompt_fields_reach_request_and_audit_without_truncation(self):
		config = settings()
		for field in PROMPT_FIELDS:
			setattr(config, field, field + "\nExact multiline guidance\n" + "x" * 1000)
		result = {
			"status": "completed",
			"id": "response",
			"output": [
				{"type": "message", "content": [{"type": "output_text", "text": json.dumps(proposal())}]}
			],
		}
		with patch.object(provider, "request_json", return_value=result) as request:
			provider.generate({}, {}, config)
		instructions = request.call_args.kwargs["json"]["instructions"]
		audit = json.loads(pasted_catalog.audit_configuration(config, instructions))
		for field, label in PROMPT_FIELDS.items():
			self.assertIn(label + ":\n" + config.get(field), instructions)
			self.assertEqual(audit[field], config.get(field))
		self.assertEqual(audit["instructions_sent"], instructions)
		self.assertNotIn("test-secret", json.dumps(audit))

	def test_prompt_limits_apply_to_combined_fields_and_clear_restores_old_prompt(self):
		config = settings()
		self.assertEqual(
			provider.instructions_for(config),
			provider.SYSTEM_PROMPT
			+ "\n"
			+ config.prescribing_constraints
			+ "\n"
			+ provider.policy_instructions(config)
			+ "\n"
			+ provider.DRAFT_CONTRACT,
		)
		config.quantity_instructions = "q" * 110000
		config.repeat_instructions = "r" * 110000
		with self.assertRaisesRegex(DraftError, "Combined prescription instructions"):
			pasted_catalog.validate_settings_content(config)
		config.repeat_instructions = "\x00"
		with self.assertRaisesRegex(DraftError, "null character"):
			pasted_catalog.validate_settings_content(config)

	def test_each_prompt_and_table_edit_invalidates_configuration_hash(self):
		config = settings()
		before = workflow.config_hash(config)
		for field in PROMPT_FIELDS:
			changed = deepcopy(config)
			setattr(changed, field, "Different guidance")
			self.assertNotEqual(before, workflow.config_hash(changed))
		config.quantity_defaults = [default_row()]
		with_rule = workflow.config_hash(config)
		self.assertNotEqual(before, with_rule)
		config.quantity_defaults[0]["name"] = "storage-only-name"
		self.assertEqual(with_rule, workflow.config_hash(config))
		config.quantity_defaults[0]["dispensing_quantity"] = 3
		self.assertEqual(with_rule, workflow.config_hash(config))
		config.quantity_defaults[0]["dispensing_uom"] = "Nos"
		self.assertNotEqual(with_rule, workflow.config_hash(config))

	def test_table_units_are_enforced_and_current_override_takes_priority(self):
		config = settings()
		config.quantity_defaults = [default_row()]
		clinical, catalog, value = case()
		catalog["rules"] = effective_rules(config)
		value["items"][0]["dispensing_uom"] = "Nos"
		with self.assertRaisesRegex(ProposalValidationError, "pack rule"):
			prescriptions.validate_complete(value, catalog, {"LATEST", "CURRENT"}, 20, clinical)
		value["items"][0]["dispensing_uom"] = "PCS"
		prescriptions.validate_complete(value, catalog, {"LATEST", "CURRENT"}, 20, clinical)
		config.quantity_defaults[0]["dispensing_uom"] = "Nos"
		catalog["rules"] = effective_rules(config)
		with self.assertRaisesRegex(ProposalValidationError, "Expected: Nos"):
			prescriptions.validate_complete(value, catalog, {"LATEST", "CURRENT"}, 20, clinical)
		clinical["current"]["instruction"] = "Send A 2 PCS"
		value["items"][0]["source_ids"].append("CURRENT")
		prescriptions.validate_complete(value, catalog, {"LATEST", "CURRENT"}, 20, clinical)

	def test_legacy_restrictions_survive_and_duplicate_rules_are_rejected(self):
		config = settings()
		config.quantity_defaults = [default_row()]
		config.medication_rules = json.dumps({"A": {"dosages": ["D1"]}})
		self.assertEqual(effective_rules(config)["A"]["dosages"], ["D1"])
		config.medication_rules = json.dumps(effective_rules(config))
		with self.assertRaisesRegex(DraftError, "duplicate"):
			effective_rules(config)
		config.medication_rules = "{}"
		config.quantity_defaults.append(default_row())
		with self.assertRaisesRegex(DraftError, "duplicate"):
			effective_rules(config)

	def test_invalid_quantity_units_missing_links_and_blocked_rules_fail(self):
		for changes in (
			{"dispensing_uom": "ml"},
			{"medication": ""},
			{"drug_code": None},
		):
			config = settings()
			config.quantity_defaults = [{**default_row(), **changes}]
			with self.subTest(changes=changes), self.assertRaises(DraftError):
				effective_rules(config)
		config.quantity_defaults = [default_row()]
		config.medication_rules = '{"A": {"blocked": true}}'
		with self.assertRaisesRegex(DraftError, "blocked"):
			effective_rules(config)
