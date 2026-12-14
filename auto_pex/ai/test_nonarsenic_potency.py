"""Other medicine identities use synthetic orders and masters, never clinical writes."""

import copy

from auto_pex.ai import prescriptions
from auto_pex.ai.schema import ProposalValidationError
from auto_pex.ai.test_followup import Base
from auto_pex.ai.test_form_policy import case
from auto_pex.ai.test_potency import potency_case

MEDICINES = ("CAUSTICUM", "BRYONIA ALBA", "SULPHUR")
SOURCES = {"CURRENT", "PREV-1"}


class OtherMedicinePotencyTests(Base):
	def test_other_medicines_keep_allowed_30_and_resolve_withdrawn_30(self):
		for name in MEDICINES:
			for mode in ("allowed", "absent", "blocked"):
				for order in ("Repeat last prescription", f"Continue {name}"):
					with self.subTest(medicine=name, mode=mode, order=order):
						raw, catalog, clinical = potency_case(mode, order, medicine=name)
						original = copy.deepcopy((raw, catalog, clinical))
						prepared, _ = prescriptions.prepare_proposal(raw, catalog, clinical)
						prescriptions.validate_complete(prepared, catalog, SOURCES, 20, clinical)
						potency = 30 if mode == "allowed" else 36
						row = prepared["items"][0]
						self.assertEqual(row["medication"], f"{name} {potency} 30ML")
						self.assertEqual(row["drug_code"], f"ITEM-{potency}")
						for field in ("dosage", "instruction", "rationale"):
							self.assertEqual(row[field], raw["items"][0][field])
						for field in ("summary", "warnings"):
							self.assertEqual(prepared[field], raw[field])
						self.assertEqual((raw, catalog, clinical), original)

	def test_other_medicine_uncertainties_require_review(self):
		for name in MEDICINES:
			for problem in ("explicit_30", "ambiguous_name", "duplicate", "missing", "blocked", "items"):
				with self.subTest(medicine=name, problem=problem):
					raw, catalog, clinical = potency_case(medicine=name)
					target = catalog["medications"][1]
					if problem == "explicit_30":
						clinical["current"]["notes"]["sr_notes"] = f"Continue {name} 30"
					elif problem == "ambiguous_name":
						clinical["current"]["notes"]["sr_notes"] = f"Continue {name[:3]}"
					elif problem == "duplicate":
						duplicate = {
							**target,
							"medication": f"{name} 36 30 ML",
							"generic_name": f"{name} 36 30 ML",
						}
						catalog["medications"].append(duplicate)
						catalog["allowed_medications"].append(duplicate["medication"])
					elif problem == "missing":
						catalog["medications"].pop()
					elif problem == "blocked":
						catalog["rules"][target["medication"]] = {"blocked": True}
					else:
						target["drug_codes"].append("OTHER-ITEM")
					prepared, _ = prescriptions.prepare_proposal(raw, catalog, clinical)
					review, issues = prescriptions.validate_for_review(
						prepared, catalog, SOURCES, 20, clinical
					)
					self.assertEqual(review["outcome"], "unable_to_draft")
					self.assertEqual(review["items"], [])
					self.assertTrue(any(i["field"] == "potency" for i in issues))
					with self.assertRaises(ProposalValidationError):
						prescriptions.validate_complete(prepared, catalog, SOURCES, 20, clinical)

	def test_mixed_repeat_resolves_each_medicine_without_cross_matching_items(self):
		raw, catalog, clinical = potency_case("blocked", medicine=MEDICINES[0])
		for name, mode in ((MEDICINES[1], "absent"), (MEDICINES[2], "allowed")):
			other, other_catalog, other_clinical = potency_case(mode, medicine=name)
			for medicine in other_catalog["medications"]:
				code = f"{name}-{medicine['drug_codes'][0]}"
				medicine["drug_code_uoms"] = {code: next(iter(medicine["drug_code_uoms"].values()))}
				medicine["drug_codes"] = [code]
			other["items"][0]["drug_code"] = f"{name}-ITEM-30"
			other_clinical["previous"][0]["prescriptions"][0]["drug_code"] = f"{name}-ITEM-30"
			raw["items"].extend(other["items"])
			catalog["medications"].extend(other_catalog["medications"])
			catalog["allowed_medications"].extend(other_catalog["allowed_medications"])
			clinical["previous"][0]["prescriptions"].extend(other_clinical["previous"][0]["prescriptions"])
		original = copy.deepcopy(clinical)
		prepared, _ = prescriptions.prepare_proposal(raw, catalog, clinical)
		prescriptions.validate_complete(prepared, catalog, SOURCES, 20, clinical)
		self.assertEqual(
			[(r["medication"], r["drug_code"]) for r in prepared["items"]],
			[
				("CAUSTICUM 36 30ML", "ITEM-36"),
				("BRYONIA ALBA 36 30ML", "BRYONIA ALBA-ITEM-36"),
				("SULPHUR 30 30ML", "SULPHUR-ITEM-30"),
			],
		)
		self.assertEqual(clinical, original)

	def test_syrup_only_excludes_other_medicine_potencies(self):
		for name in MEDICINES:
			with self.subTest(medicine=name):
				raw, catalog, clinical = potency_case(order="Add Only 2 units of Syrup", medicine=name)
				syrup, syrup_catalog, _ = case("Syrup")
				new = copy.deepcopy(raw["items"][0])
				new.update(medication=f"{name} 36 30ML", drug_code="ITEM-36")
				raw["items"].extend([new, syrup["items"][0]])
				clinical["previous"][0]["prescriptions"].append(copy.deepcopy(syrup["items"][0]))
				catalog["medications"].extend(syrup_catalog["medications"])
				catalog["allowed_medications"].append(syrup["items"][0]["medication"])
				prepared, _ = prescriptions.prepare_proposal(raw, catalog, clinical)
				prescriptions.validate_complete(prepared, catalog, SOURCES, 20, clinical)
				self.assertEqual([r["medication"] for r in prepared["items"]], ["AL-KF (SYRUP) 125ML"])
