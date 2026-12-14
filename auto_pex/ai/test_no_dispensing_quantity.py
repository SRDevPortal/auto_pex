"""The retired count cannot influence AI drafts, units, approval or stored history."""

import copy
import json
from unittest.mock import patch

from auto_pex.ai import prescriptions, provider
from auto_pex.ai.schema import ITEM_SCHEMA, ProposalValidationError
from auto_pex.ai.settings_policy import default_prescription_policy, effective_rules
from auto_pex.ai.test_followup import Base, settings
from auto_pex.ai.test_form_policy import case
from auto_pex.ai.test_quantity_overrides import case as repeat_case


class NoDispensingQuantityTests(Base):
	def test_only_quantity_is_removed_from_response_schema_and_legacy_review(self):
		self.assertNotIn("dispensing_quantity", ITEM_SCHEMA["properties"])
		self.assertIn("dispensing_uom", ITEM_SCHEMA["properties"])
		for form in ("Syrup", "Cream", "Drops"):
			for quantity in (None, "", 0, 17, -1, True, "obsolete", 10**400):
				with self.subTest(form=form, quantity=quantity):
					raw, catalog, context = case(form)
					raw["items"][0].update(dispensing_quantity=quantity, dispensing_uom="Nos")
					before = copy.deepcopy(raw)
					prepared, _ = prescriptions.prepare_proposal(raw, catalog, context)
					accepted, issues = prescriptions.validate_for_review(
						prepared, catalog, {"CURRENT", "PREV-1"}, 20, context
					)
					self.assertEqual(issues, [])
					row = accepted["items"][0]
					self.assertNotIn("dispensing_quantity", row)
					self.assertEqual(
						row, {k: v for k, v in before["items"][0].items() if k != "dispensing_quantity"}
					)
					self.assertEqual(raw, before)

	def test_unit_is_still_required_when_configured_and_invalid_unit_is_rejected(self):
		raw, catalog, context = case("Syrup")
		catalog["prescription_policy"] = default_prescription_policy()
		catalog["prescription_policy"]["dispensing_optional"] = False
		for unit in ("", "UNKNOWN"):
			raw["items"][0]["dispensing_uom"] = unit
			with self.assertRaises(ProposalValidationError) as error:
				prescriptions.validate_complete(raw, catalog, {"CURRENT", "PREV-1"}, 20, context)
			self.assertTrue(all(issue["field"] == "dispensing_uom" for issue in error.exception.issues))
		raw["items"][0]["dispensing_uom"] = "Nos"
		del raw["items"][0]["dispensing_quantity"]
		prescriptions.validate_complete(raw, catalog, {"CURRENT", "PREV-1"}, 20, context)

	def test_request_excludes_legacy_counts_but_preserves_current_planned_pack_orders(self):
		context, catalog, raw = repeat_case()
		context["current"]["instruction"] = "Send A 3 PCS"
		context["previous"][0]["prescriptions"][0]["auto_pex_dispensing_quantity"] = 99
		before = copy.deepcopy(context)
		response = {
			"status": "completed",
			"output": [{"type": "message", "content": [{"type": "output_text", "text": json.dumps(raw)}]}],
		}
		with patch.object(provider, "request_json", return_value=response) as request:
			provider.generate(context, catalog, settings())
		payload = request.call_args.kwargs["json"]
		self.assertNotIn('"dispensing_quantity"', payload["input"])
		self.assertNotIn('"auto_pex_dispensing_quantity"', payload["input"])
		data = json.loads(payload["input"])
		self.assertEqual(data["repeat_baseline"]["quantity_overrides"][0]["planned_packs"], 3)
		self.assertEqual(data["repeat_baseline"]["quantity_overrides"][0]["dispensing_uom"], "PCS")
		self.assertEqual(context, before)

	def test_old_count_settings_are_ignored_but_other_restrictions_survive(self):
		config = settings()
		config.medication_rules = json.dumps(
			{
				"A": {
					"dosages": ["BID"],
					"repeat_dispensing": [
						{
							"drug_code": "ITEM-A",
							"period": "MONTH",
							"dispensing_quantity": -1,
							"dispensing_uom": "PCS",
						}
					],
				}
			}
		)
		rules = effective_rules(config)
		self.assertEqual(rules["A"]["dosages"], ["BID"])
		self.assertEqual(
			rules["A"]["repeat_dispensing"],
			[{"drug_code": "ITEM-A", "period": "MONTH", "dispensing_uom": "PCS"}],
		)

	def test_combined_unit_warning_survives_only_when_unit_is_required_and_missing(self):
		raw, catalog, context = case("Cream")
		catalog["prescription_policy"] = default_prescription_policy()
		catalog["prescription_policy"]["dispensing_optional"] = False
		raw["warnings"] = [
			"Dispensing quantity is missing.",
			"Quantity and unit are missing.",
			"Clinical followup needs review.",
		]
		prepared, _ = prescriptions.prepare_proposal(raw, catalog, context)
		self.assertEqual(
			prepared["warnings"], ["Dispensing Unit is missing.", "Clinical followup needs review."]
		)
		raw["items"][0]["dispensing_uom"] = "Nos"
		prepared, _ = prescriptions.prepare_proposal(raw, catalog, context)
		self.assertEqual(prepared["warnings"], raw["warnings"][2:])
