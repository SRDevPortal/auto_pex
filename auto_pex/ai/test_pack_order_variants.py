"""Current totals must survive surrounding notes, repeat validation and configurable Oil rules."""

import copy

from auto_pex.ai import history, prescriptions
from auto_pex.ai.repeat import repeat_baseline
from auto_pex.ai.settings_policy import default_prescription_policy
from auto_pex.ai.test_followup import Base
from auto_pex.ai.test_form_policy import case


def cream_case(order):
	raw, catalog, context = case("Cream", order)
	# The basic fixture shares its notes dictionary. Real history has independent records.
	context["previous"][0]["notes"] = {}
	context["previous"][0]["date"] = "2026-09-01"
	catalog["dosages"] += ["5 UNITS", "6 UNITS", "10 UNITS"]
	return raw, catalog, context


class PackOrderVariantTests(Base):
	def test_explicit_totals_survive_notes_and_repeat_on_same_or_separate_lines(self):
		for count in (5, 6, 10):
			for template in (
				"Send {n} pieces of Le Cream",
				"Patient improved. Send {n} pieces of Le Cream",
				"Repeat last prescription. Send {n} pieces of Le Cream",
				"Repeat last prescription\nSend {n} pieces of Le Cream",
				"Send only {n} pieces of Le Cream. Continue followup.",
				"<p>Repeat last prescription</p><p>Send Le Cream - {n} PCS</p>",
			):
				with self.subTest(count=count, template=template):
					raw, catalog, context = cream_case(template.format(n=count))
					old = copy.deepcopy(context)
					prepared, _ = prescriptions.prepare_proposal(raw, catalog, context)
					prescriptions.validate_complete(
						prepared, catalog, history.source_ids(context), 20, context
					)
					self.assertEqual(prepared["items"][0]["dosage"], f"{count} UNITS")
					self.assertEqual(prepared["items"][0]["instruction"], raw["items"][0]["instruction"])
					self.assertNotIn("dispensing_quantity", prepared["items"][0])
					self.assertEqual(context, old)
					if "Repeat" in template:
						self.assertFalse(repeat_baseline(context, catalog)["issues"])

	def test_signed_incremental_and_unstructured_counts_cannot_silently_use_default(self):
		for order in (
			"Send Le Cream -5 PCS",
			"Send Le Cream -5 PC",
			"Send Le Cream +5 PCS",
			"Send -5 pieces of Le Cream",
			"Add 2 more pieces of Le Cream",
			"Patient improved send 5 pieces of Le Cream",
			"Send 5.5 pieces of Le Cream",
			"Send zero pieces of Le Cream",
			"Send 5 pieces of Le Cream; send 6 pieces of Le Cream",
		):
			with self.subTest(order=order):
				raw, catalog, context = cream_case(order)
				prepared, _ = prescriptions.prepare_proposal(raw, catalog, context)
				issues = prescriptions.collect_issues(
					prepared, catalog, history.source_ids(context), 20, context
				)
				self.assertTrue(any(i["field"] == "current_order" for i in issues))

	def test_missing_dosage_and_disabled_override_fail_instead_of_silent_fallback(self):
		for mode in ("missing_dosage", "disabled_override"):
			raw, catalog, context = cream_case("Send 5 pieces of Le Cream")
			if mode == "missing_dosage":
				catalog["dosages"].remove("5 UNITS")
			else:
				catalog["prescription_policy"] = default_prescription_policy()
				catalog["prescription_policy"]["form_rules"][2]["allow_order_override"] = False
			prepared, _ = prescriptions.prepare_proposal(raw, catalog, context)
			issues = prescriptions.collect_issues(prepared, catalog, history.source_ids(context), 20, context)
			self.assertTrue(any(i["field"] in ("dosage", "current_order") for i in issues))

	def test_configured_oil_and_cream_totals_remain_independent(self):
		raw, catalog, context = cream_case("Send 5 pieces of Le Cream and 6 units of Test Oil")
		oil = {**catalog["medications"][0], "medication": "Test Oil", "dosage_form": "Oil"}
		catalog["medications"].append(oil)
		catalog["dosage_forms"].append("Oil")
		catalog["prescription_policy"] = default_prescription_policy()
		catalog["prescription_policy"]["form_rules"].append(
			{
				"dosage_form": "Oil",
				"dosage_meaning": "Planned Packs",
				"default_packs": 2,
				"allow_order_override": True,
			}
		)
		raw["items"].append(
			{
				**raw["items"][0],
				"medication": "Test Oil",
				"dosage_form": "Oil",
				"dosage": "2 UNIT",
				"instruction": "Synthetic authorized oil directions",
			}
		)
		context["previous"][0]["prescriptions"] = copy.deepcopy(raw["items"])
		prepared, _ = prescriptions.prepare_proposal(raw, catalog, context)
		prescriptions.validate_complete(prepared, catalog, history.source_ids(context), 20, context)
		self.assertEqual([r["dosage"] for r in prepared["items"]], ["5 UNITS", "6 UNITS"])
		prepared["items"][1]["dosage"] = "5 UNITS"
		self.assertTrue(
			any(
				i["field"] == "dosage" and i["row"] == 2
				for i in prescriptions.collect_issues(
					prepared, catalog, history.source_ids(context), 20, context
				)
			)
		)
