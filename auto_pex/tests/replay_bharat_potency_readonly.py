"""Mock repeat orders against live Bharat settings/masters, using GET requests only.

From bench: env/bin/python apps/auto_pex/auto_pex/tests/replay_bharat_potency_readonly.py
Orders, schedules and history are synthetic. Medication identities, allowed/blocked rules
and linked Items are read from ERP. No model calls, clinical writes or saved ERP snapshots.
"""

import copy
import csv
import io
import json
import re
from pathlib import Path
from urllib.parse import quote

import requests

from auto_pex.ai import history, prescriptions
from auto_pex.ai.form_policy import directions
from auto_pex.ai.pasted_catalog import additional_ids
from auto_pex.ai.potency import identity
from auto_pex.ai.settings_policy import effective_rules, potency_policy
from auto_pex.ai.test_potency import potency_case

MEDICINES = {"ARSENIC ALBUM": 36, "CAUSTICUM": 36, "BRYONIA ALBA": 36, "SULPHUR": 30}


def run():
	env = (Path(__file__).resolve().parents[4] / ".env.local").read_text()
	match = re.search(
		r"(?im)^baseurl\s*=\s*https://bhomeo\.buopso\.net/?\s*\r?\n\s*authorization\s*=\s*(token\s+[^\r\n]+)",
		env,
	)
	if not match:
		raise RuntimeError("Bharat credential section not found")
	request_count = 0
	with requests.Session() as session:
		session.headers["Authorization"] = match[1].strip()
		cache = {}

		def get(kind, name):
			nonlocal request_count
			key = kind, name
			if key not in cache:
				url = (
					"https://bhomeo.buopso.net/api/resource/"
					+ quote(kind, safe="")
					+ "/"
					+ quote(name, safe="")
				)
				response = session.get(url, timeout=30, allow_redirects=False)
				request_count += 1
				if response.status_code != 200:
					raise RuntimeError(f"Read-only {kind} request returned HTTP {response.status_code}")
				cache[key] = response.json()["data"]
			return cache[key]

		settings = get("Auto Pex AI Settings", "Auto Pex AI Settings")
		mapped = {
			row["medication_id"]: row
			for row in csv.DictReader(io.StringIO(settings.get("medicine_catalog") or ""))
		}
		allowed = set(mapped) | additional_ids(settings)
		rules = effective_rules(settings)
		results = []
		for name, expected_potency in MEDICINES.items():
			raw, catalog, clinical = potency_case(medicine=name)
			old = f"{name} 30 30ML"
			# Read every allowed identity for this medicine, including duplicate spellings.
			names = {old} | {
				candidate
				for candidate in allowed
				if identity(candidate) and identity(candidate)["medicine"] == name.casefold()
			}
			catalog.update(
				allowed_medications=sorted(allowed),
				rules=rules,
				medications=[],
				repeat_potency_policy=potency_policy(settings),
			)
			for medication in sorted(names):
				doc = get("Medication", medication)
				item_uoms = {}
				for link in doc.get("linked_items") or []:
					item = get("Item", link["item"])
					if not item.get("disabled") and item.get("stock_uom") in ("PCS", "Nos"):
						item_uoms[item["name"]] = [item["stock_uom"]]
				catalog["medications"].append(
					{
						"medication": medication,
						**{
							key: doc.get(key)
							for key in (
								"generic_name",
								"disabled",
								"medication_class",
								"dosage_form",
								"strength",
								"strength_uom",
							)
						},
						"drug_codes": sorted(item_uoms),
						"drug_code_uoms": item_uoms,
						"pasted_knowledge": mapped.get(medication),
					}
				)
				if medication == old:
					# A retired historical Item need not satisfy today's active Item requirements.
					links = doc.get("linked_items") or []
					code = links[0]["item"] if links else "MOCK-HISTORICAL-ITEM"
					raw["items"][0].update(
						drug_code=code,
						dispensing_quantity=0,
						dispensing_uom="",
						dosage_form=doc["dosage_form"],
						medication_class=doc["medication_class"],
					)
			clinical["previous"][0]["prescriptions"] = copy.deepcopy(raw["items"])
			original = copy.deepcopy(clinical)
			prepared, _ = prescriptions.prepare_proposal(raw, catalog, clinical)
			prescriptions.validate_complete(prepared, catalog, {"CURRENT", "PREV-1"}, 20, clinical)
			row = prepared["items"][0]
			assert identity(row["medication"])["potency"] == expected_potency, name
			assert clinical == original
			assert prepared["warnings"] == raw["warnings"] and prepared["summary"] == raw["summary"]
			assert row["instruction"] == raw["items"][0]["instruction"]
			assert row["dosage"] == raw["items"][0]["dosage"]
			explicit = copy.deepcopy(clinical)
			explicit["current"]["notes"]["sr_notes"] = f"Continue {name} 30"
			proposal, _ = prescriptions.prepare_proposal(raw, catalog, explicit)
			review, issues = prescriptions.validate_for_review(
				proposal, catalog, {"CURRENT", "PREV-1"}, 20, explicit
			)
			assert review["outcome"] == "unable_to_draft" and not review["items"]
			assert any(i["field"] == "potency" for i in issues)
			results.append(
				{
					"medicine": name,
					"30_currently_allowed": old in allowed and not rules.get(old, {}).get("blocked"),
					"30_blocked": bool(rules.get(old, {}).get("blocked")),
					"draft_medication": row["medication"],
					"verified_linked_item": row["drug_code"],
					"history_preserved": True,
					"directions_preserved": True,
					"change_notice_added": False,
					"explicit_30_requires_review": True,
					"validation": "passed",
				}
			)
			if name == "ARSENIC ALBUM":
				saved = get("Auto Pex AI Draft", "6bj124cmr1")
				historical_context = json.loads(saved["context_json"])
				original_history = copy.deepcopy(historical_context["previous"])
				latest = max(
					(s for s in historical_context["previous"] if s["docstatus"] == 1 and s["prescriptions"]),
					key=lambda s: s["date"],
				)
				previous = next(r for r in latest["prescriptions"] if r["medication"] == old)
				duration = get("Prescription Duration", previous["period"])
				catalog["periods"] = [duration["name"]]
				dosage = get("Prescription Dosage", previous["dosage"])
				catalog["dosages"] = [dosage["name"]]
				catalog["dosage_definitions"] = [
					{
						"name": dosage["name"],
						"schedule": [
							{k: r.get(k) for k in ("strength", "strength_time")}
							for r in dosage.get("dosage_strength", [])
						],
					}
				]
				historical_context["current"]["notes"]["sr_notes"] = "Continue ARSENIC ALBUM"
				historical_context["current"]["instruction"] = ""
				continuation = copy.deepcopy(raw)
				continuation["items"] = [
					{
						**raw["items"][0],
						**{
							k: previous[k]
							for k in ("medication", "medication_class", "dosage", "period", "dosage_form")
						},
						"instruction": directions(previous),
						"source_ids": [latest["id"]],
					}
				]
				resolved, _ = prescriptions.prepare_proposal(continuation, catalog, historical_context)
				prescriptions.validate_complete(
					resolved, catalog, history.source_ids(historical_context), 20, historical_context
				)
				assert resolved["items"][0]["medication"] == "ARSENIC ALBUM 36 30ML"
				assert resolved["items"][0]["drug_code"] == "ARSENIC ALBUM 36 30ML"
				assert historical_context["previous"] == original_history
				assert resolved["items"][0]["instruction"] == directions(previous)
				results[-1]["real_historical_30_continuation_with_mock_current_order"] = "passed"
	return {
		"orders_and_history": "synthetic",
		"catalog_and_items": "live Bharat ERP",
		"http_get_requests": request_count,
		"remote_writes": 0,
		"model_calls": 0,
		"results": results,
	}


if __name__ == "__main__":
	print(json.dumps(run(), indent=2))
