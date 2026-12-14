"""Editable prompt/data controls reach requests and invalidate old drafts."""

import json
from pathlib import Path
from unittest.mock import patch

from auto_pex.ai import pasted_catalog, provider, reports, workflow
from auto_pex.ai.schema import DraftError
from auto_pex.ai.settings_policy import BASE_PROMPT_FIELDS, PROMPT_FIELDS, RESPONSE_LIMITS, response_limit
from auto_pex.ai.test_followup import Base, catalog, context, proposal, settings
from auto_pex.ai.test_reports import extraction, source


def completed(value):
	return {
		"status": "completed",
		"output": [{"type": "message", "content": [{"type": "output_text", "text": json.dumps(value)}]}],
	}


class ConfigurablePromptTests(Base):
	def test_custom_draft_prompt_and_guidance_reach_request_with_contract(self):
		config = settings()
		config.draft_prompt = "Custom base\nSecond line"
		config.data_instructions = "Explain inconsistent dates"
		config.catalog_instructions = "Use formulation descriptions"
		config.draft_max_output_tokens = 8000
		config.report_prompt = "REPORT ONLY"
		with patch.object(provider, "request_json", return_value=completed(proposal())) as request:
			provider.generate(context(), catalog(), config)
		payload = request.call_args.kwargs["json"]
		self.assertEqual(payload["max_output_tokens"], 8000)
		for value in (
			config.draft_prompt,
			config.data_instructions,
			config.catalog_instructions,
			provider.DRAFT_CONTRACT,
		):
			self.assertIn(value, payload["instructions"])
		self.assertNotIn(config.report_prompt, payload["instructions"])
		self.assertTrue(payload["instructions"].endswith(provider.DRAFT_CONTRACT))

	def test_report_prompt_model_and_budget_match_audit(self):
		config = settings()
		config.report_prompt = "Custom extraction\nPreserve result labels"
		config.report_model = "synthetic-report-model"
		config.report_max_output_tokens = 16000
		config.draft_prompt = "DRAFT ONLY"
		with patch.object(provider, "request_json", return_value=completed(extraction())) as request:
			provider.extract_report(source(), b"synthetic", config)
		payload = request.call_args.kwargs["json"]
		self.assertEqual(payload["model"], config.report_model)
		self.assertEqual(payload["max_output_tokens"], 16000)
		self.assertEqual(payload["instructions"], config.report_prompt + "\n" + provider.REPORT_CONTRACT)
		self.assertNotIn(config.draft_prompt, payload["instructions"])
		audit = json.loads(pasted_catalog.audit_configuration(config, provider.instructions_for(config)))
		self.assertEqual(audit["report_reader_instructions"], payload["instructions"])
		self.assertEqual(audit["effective_report_model"], payload["model"])
		self.assertEqual(audit["effective_response_limits"]["report_max_output_tokens"], 16000)
		self.assertNotIn("test-secret", json.dumps(audit))

	def test_blank_prompt_and_response_limits_use_existing_defaults(self):
		for blank in (None, "", " \n "):
			config = settings()
			config.draft_prompt = config.report_prompt = blank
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
			self.assertEqual(provider.report_instructions_for(config), reports.EXTRACTION_PROMPT)
		for field, default in RESPONSE_LIMITS.items():
			self.assertEqual(response_limit(config, field), default)

	def test_every_new_control_invalidates_pending_drafts(self):
		config = settings()
		before = workflow.config_hash(config)
		for field in (*PROMPT_FIELDS, *BASE_PROMPT_FIELDS, "report_model", *RESPONSE_LIMITS):
			with self.subTest(field=field):
				config = settings()
				setattr(config, field, 9000 if field in RESPONSE_LIMITS else "Changed policy")
				self.assertNotEqual(workflow.config_hash(config), before)

	def test_invalid_budgets_and_oversized_prompts_fail_before_network(self):
		for field in RESPONSE_LIMITS:
			for value in (0, -1, 999, 32001, True, 1000.5, "6000"):
				config = settings()
				setattr(config, field, value)
				with (
					self.subTest(field=field, value=value),
					patch.object(provider, "request_json") as request,
					self.assertRaises(DraftError),
				):
					provider.extract_report(source(), b"synthetic", config)
				request.assert_not_called()
		for field in BASE_PROMPT_FIELDS:
			config = settings()
			setattr(config, field, "x" * 200001)
			with self.assertRaises(DraftError):
				pasted_catalog.validate_settings_content(config)

	def test_prompt_sections_collapse_and_original_workflow_connection_controls_stay_visible(self):
		path = Path(__file__).parents[1] / "auto_pex/doctype/auto_pex_ai_settings/auto_pex_ai_settings.json"
		meta = json.loads(path.read_text())
		fields = {row["fieldname"]: row for row in meta["fields"]}
		self.assertEqual(len(fields), len(meta["field_order"]))
		self.assertEqual(set(fields), set(meta["field_order"]))
		top = [
			"enabled",
			"auto_generate",
			"automation_user",
			"eligible_status",
			"review_status",
			"approved_status",
			"model",
			"openai_api_key",
			"draft_max_output_tokens",
			"request_timeout",
			"retry_limit",
		]
		self.assertEqual(meta["field_order"][: len(top)], top)
		section = None
		for name in meta["field_order"]:
			field = fields[name]
			if field["fieldtype"] == "Section Break":
				section = field
			elif name not in top:
				self.assertTrue(section and section.get("collapsible"), name)
		for name in (*PROMPT_FIELDS, *BASE_PROMPT_FIELDS, *RESPONSE_LIMITS, "report_model"):
			self.assertIn(name, fields)
