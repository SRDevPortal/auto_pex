"""Live Bharat masters + synthetic orders through local worker, approval and print mocks.

GET only. No model calls or remote writes. Oil's two-pack default is a test setting,
not a recommended count and not installed in Bharat. No patient snapshots are saved.
"""

import copy
import json
import re
from pathlib import Path
from unittest.mock import MagicMock, patch
from urllib.parse import quote

import frappe
import requests
from jinja2.sandbox import SandboxedEnvironment

from auto_pex.ai import history, prescriptions, provider, workflow
from auto_pex.ai.pasted_catalog import additional_ids, parse_catalog
from auto_pex.ai.print_formats import patch_directions
from auto_pex.ai.schema import TABLES, DraftError, encounter_snapshot, fingerprint
from auto_pex.ai.settings_policy import effective_rules, prescription_policy
from auto_pex.ai.test_followup import Doc, WorkflowTests, context, proposal


def worker_approval_print(raw, catalog, clinical, policy, template, expected):
	"""Production entry points; all persistence, doctor identity and AI calls mocked."""
	harness = WorkflowTests("test_prompt_policy_change_requires_regeneration")
	harness.setUp()
	try:
		doc, config, _, draft = harness.make_review()
		config.approved_status = "Prx Ready"
		config.prescription_form_rules = copy.deepcopy(policy["form_rules"])
		config.dispensing_optional = int(policy["dispensing_optional"])
		doc.sr_notes = clinical["current"]["notes"]["sr_notes"]
		doc.sr_homeopathy_practitioner_name = "Synthetic reviewer"
		doc.sr_pe_order_items = [Doc(sr_item_code="MOCK-SCANNED-ITEM", sr_item_qty=7)]
		draft.input_hash = fingerprint(encounter_snapshot(doc))
		draft.settings_hash = workflow.config_hash(config)
		draft.status, draft.requested_by = "Queued", "reviewer"
		draft.check_permission = MagicMock()
		harness.db.get_value.return_value = "MOCK-PRACTITIONER"
		previous = copy.deepcopy(clinical["previous"])

		def get_doc(kind, *args, **kwargs):
			if kind == "Patient Encounter":
				return doc
			if kind == workflow.DRAFT:
				return draft
			raise AssertionError(f"Unexpected document access: {kind}")

		with (
			patch.object(frappe, "get_doc", side_effect=get_doc),
			patch.object(frappe, "set_user"),
			patch.object(frappe, "cache", MagicMock()),
			patch.object(
				frappe,
				"get_meta",
				return_value=MagicMock(has_field=lambda f: f != "auto_pex_dispensing_quantity"),
			),
			patch.object(workflow, "check_reviewer"),
			patch.object(workflow, "get_settings", return_value=config),
			patch.object(workflow, "now_datetime", return_value="mock-now"),
			patch.object(history, "fetch_history", return_value=clinical),
			patch.object(history, "medication_catalog", return_value=catalog),
			patch.object(provider, "generate", return_value=(raw, "mock-response", {})) as generate,
		):
			workflow.generate_draft("DRAFT")
			assert draft.status == "Ready", (draft.status, draft.get("failure_reason"))
			assert all(not doc.get(table) for table in TABLES.values())
			assert all("dispensing_quantity" not in row for row in draft.items)
			assert [r["dosage"] for r in draft.items] == expected
			draft.items = [Doc(**row) for row in draft.items]
			assert workflow.approve_draft("DRAFT", "v1")["status"] == "Approved"
			try:
				workflow.approve_draft("DRAFT", "v1")
			except DraftError:
				pass
			else:
				raise AssertionError("Duplicate approval was accepted")
			generate.assert_called_once()
		assert doc.sr_encounter_status == "Prx Ready"
		applied = [row for table in TABLES.values() for row in doc.get(table, [])]
		assert len(applied) == len(expected)
		for row in applied:
			master = next(m for m in catalog["medications"] if m["medication"] == row["medication"])
			assert row["strength"] == master["strength"] and row["strength_uom"] == master["strength_uom"]
			assert row["drug_code"] in master["drug_codes"]
			assert "auto_pex_dispensing_quantity" not in row
		assert clinical["previous"] == previous
		assert doc.sr_pe_order_items[0].sr_item_qty == 7
		# Render the actual medicine-row blocks, without the live patient/header lookups.
		patched = patch_directions(template)
		loops = [
			loop
			for table in TABLES.values()
			for loop in re.findall(
				r"{%\s*for\s+row\s+in\s+doc\." + table + r"\s*%}.*?{%\s*endfor\s*%}", patched, re.S
			)
			if "instr_txt" in loop
		]
		assert len(loops) == 3
		html = SandboxedEnvironment().from_string("\n".join(loops)).render(doc=doc)
		for row in applied:
			assert row["dosage"] in html and row["comment"] in html
	finally:
		harness.doCleanups()


def run():
	env = (Path(__file__).resolve().parents[4] / ".env.local").read_text()
	match = re.search(
		r"(?im)^baseurl\s*=\s*https://bhomeo\.buopso\.net/?\s*\r?\n\s*authorization\s*=\s*(token\s+[^\r\n]+)",
		env,
	)
	if not match:
		raise RuntimeError("Bharat credential section not found")
	count = 0
	with requests.Session() as session:
		session.headers["Authorization"] = match[1].strip()

		def get(kind, name=None, **params):
			nonlocal count
			url = "https://bhomeo.buopso.net/api/resource/" + quote(kind, safe="")
			if name:
				url += "/" + quote(name, safe="")
			response = session.get(url, params=params, timeout=30, allow_redirects=False)
			count += 1
			if response.status_code != 200:
				raise RuntimeError(f"Read-only {kind} request returned HTTP {response.status_code}")
			return response.json()["data"]

		settings = get("Auto Pex AI Settings", "Auto Pex AI Settings")
		policy = prescription_policy(settings)
		oil_saved = any(r["dosage_form"].casefold() == "oil" for r in policy["form_rules"])
		if not oil_saved:
			policy["form_rules"].append(
				{
					"dosage_form": "Oil",
					"dosage_meaning": "Planned Packs",
					"default_packs": 2,
					"allow_order_override": True,
				}
			)
		mapped = {r["medication_id"]: r for r in parse_catalog(settings["medicine_catalog"])}
		allowed = set(mapped) | additional_ids(settings)
		catalog = {
			"medications": [],
			"rules": effective_rules(settings),
			"prescription_policy": policy,
			"dosage_forms": ["Cream", "Syrup", "Oil"],
			"periods": ["30 Day"],
			"dispensing_uoms": ["PCS", "Nos"],
		}
		get("Prescription Duration", "30 Day")
		dosages = get(
			"Prescription Dosage",
			fields='["name"]',
			filters=json.dumps([["name", "like", "%UNIT%"]]),
			limit_page_length=150,
		)
		catalog["dosages"] = [r["name"] for r in dosages]
		catalog["dosage_definitions"] = []
		for name in catalog["dosages"]:
			dosage = get("Prescription Dosage", name)
			catalog["dosage_definitions"].append(
				{
					"name": name,
					"schedule": [
						{k: r.get(k) for k in ("strength", "strength_time")}
						for r in dosage.get("dosage_strength", [])
					],
				}
			)
		for name in ("Le Cream 30 gm", "AL-KF (SYRUP) 125ML", "PSO Oil 100 ML"):
			assert name in allowed and not catalog["rules"].get(name, {}).get("blocked")
			master = get("Medication", name)
			assert not master.get("disabled")
			units = {}
			for link in master["linked_items"]:
				item = get("Item", link["item"])
				if not item.get("disabled") and item.get("stock_uom") in ("PCS", "Nos"):
					units[item["name"]] = [item["stock_uom"]]
			assert units, "No supported active linked Item"
			catalog["medications"].append(
				{
					"medication": name,
					**{
						k: master.get(k)
						for k in ("medication_class", "dosage_form", "strength", "strength_uom")
					},
					"drug_codes": list(units),
					"drug_code_uoms": units,
					"pasted_knowledge": mapped[name],
				}
			)
		template = get("Print Format", "Bharat Patient Encounter")["html"]

	results = []
	for medicine in catalog["medications"]:
		form = medicine["dosage_form"]
		rule = next(r for r in policy["form_rules"] if r["dosage_form"] == form)
		variants = [("default", "", rule["default_packs"])]
		for total in (5, 6, 10):
			for prefix in ("", "Patient improved. ", "Repeat last prescription. "):
				variants.append(
					("override", prefix + f"Send {total} pieces of {medicine['medication']}", total)
				)
		variants.append(("only", f"Add Only 2 units of {form}", 2))
		for kind, order, total in variants:
			raw, clinical = proposal(), copy.deepcopy(context())
			clinical["current"]["notes"] = {"sr_notes": order or "Routine followup"}
			clinical["previous"][0].update(notes={}, date="2026-09-01")
			row = raw["items"][0]
			row.update(
				medication=medicine["medication"],
				medication_class=medicine["medication_class"],
				drug_code=medicine["drug_codes"][0],
				dosage_form=form,
				period="30 Day",
				dosage="3 UNIT" if form == "Cream" else "2 UNIT",
				instruction=f"Synthetic authorized {form} directions",
				dispensing_uom="",
				source_ids=["CURRENT", "PREV-1"],
			)
			clinical["previous"][0]["prescriptions"] = [copy.deepcopy(row)]
			if kind == "only":
				raw["items"].append({**row, "medication": "MOCK-UNREQUESTED"})
			expected = next(d for d in (f"{total} UNIT", f"{total} UNITS") if d in catalog["dosages"])
			worker_approval_print(raw, catalog, clinical, policy, template, [expected])
			results.append({"form": form, "case": kind, "dosage": expected, "result": "passed"})
	return {
		"http_get_requests": count,
		"remote_writes": 0,
		"model_calls": 0,
		"worker_approval_print_mock_cases": len(results),
		"oil_rule_already_saved_in_bharat": oil_saved,
		"oil_default_if_added_for_mock_only": None if oil_saved else 2,
		"actual_bharat_dosages": catalog["dosages"],
		"live_print_patch_needed": patch_directions(template) != template,
		"results": results,
	}


if __name__ == "__main__":
	print(json.dumps(run(), indent=2))
