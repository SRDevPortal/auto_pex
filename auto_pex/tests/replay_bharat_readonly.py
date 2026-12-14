"""GET-only Bharat audit and in-memory mock replay. Never saves clinical snapshots.

Run from bench: env/bin/python apps/auto_pex/auto_pex/tests/replay_bharat_readonly.py
Only credentials for the fixed Bharat origin are read from the bench .env.local.
Output contains validation metadata and medication identifiers, not patient notes.
"""

import copy
import json
import re
from collections import Counter
from pathlib import Path
from urllib.parse import quote

import requests

from auto_pex.ai import history, prescriptions
from auto_pex.ai.repeat import repeat_baseline
from auto_pex.ai.schema import TABLES, DraftError, without_dispensing_quantity
from auto_pex.ai.settings_policy import effective_rules

ORIGIN = "https://bhomeo.buopso.net"


def run():
	env = (Path(__file__).resolve().parents[4] / ".env.local").read_text()
	match = re.search(
		r"(?im)^baseurl\s*=\s*https://bhomeo\.buopso\.net/?\s*\r?\n\s*authorization\s*=\s*(token\s+[^\r\n]+)",
		env,
	)
	if not match:
		raise RuntimeError("Bharat credential section not found")
	session = requests.Session()
	session.headers["Authorization"] = match[1].strip()
	cache, calls = {}, []

	def get(kind, name=None, **params):
		key = (kind, name)
		if name and key in cache:
			return cache[key]
		path = "/api/resource/" + quote(kind, safe="")
		if name:
			path += "/" + quote(name, safe="")
		response = session.get(ORIGIN + path, params=params, timeout=30, allow_redirects=False)
		calls.append(kind)
		if response.status_code != 200:
			raise RuntimeError(f"Read-only {kind} request returned HTTP {response.status_code}")
		data = response.json()["data"]
		if name:
			cache[key] = data
		return data

	settings = get("Auto Pex AI Settings", "Auto Pex AI Settings")
	result = {
		"http_methods": ["GET"],
		"automatic_generation": settings.get("auto_generate"),
		"live_has_new_prompt_fields": "quantity_instructions" in settings,
		"failed_drafts": [],
		"catalog_checks": [],
	}
	failed, offset = [], 0
	while True:
		page = get(
			"Auto Pex AI Draft",
			fields=json.dumps(["name", "status"]),
			filters=json.dumps({"status": "Failed"}),
			limit_start=offset,
			limit_page_length=100,
		)
		failed.extend(page)
		if len(page) < 100:
			break
		offset += 100
	checked_meds = set()
	for entry in failed:
		draft = get("Auto Pex AI Draft", entry["name"])
		context = json.loads(draft.get("context_json") or "{}")
		catalog = json.loads(draft.get("catalog_json") or "{}")
		proposal = json.loads(draft.get("original_response") or "null")
		summary = {
			"draft": draft["name"],
			"accepted_rows": len(draft.get("items") or []),
			"has_failure_message": bool(draft.get("failure_reason")),
			"failure_stage": context.get("failure", {}).get("stage"),
		}
		if not isinstance(proposal, dict) or not catalog or not context.get("current"):
			summary["replay"] = "not replayable: saved proposal, catalog or history incomplete"
			result["failed_drafts"].append(summary)
			continue
		baseline = repeat_baseline(context)
		issues = prescriptions.collect_issues(
			proposal, catalog, history.source_ids(context), settings.get("max_medications") or 20, context
		)
		summary.update(
			replay="rejected" if issues else "no current validation issues",
			findings=len(issues),
			fields=dict(Counter(i["field"] for i in issues)),
			baseline=baseline["source_id"],
		)
		baseline_rows = []
		if baseline["source_id"]:
			old = next(s for s in context["previous"] if s["id"] == baseline["source_id"])
			live = get("Patient Encounter", baseline["source_id"])
			saved_meds = sorted(row.get("medication") for row in old["prescriptions"])
			baseline_rows = old["prescriptions"]
			live_meds = sorted(
				row.get("medication")
				for table in TABLES.values()
				for row in live.get(table, [])
				if row.get("medication")
			)
			summary["baseline_still_submitted"] = live["docstatus"] == 1
			summary["baseline_medicine_list_matches_live"] = saved_meds == live_meds
		for name in sorted(
			{
				r.get("medication")
				for r in [*proposal.get("items", []), *baseline_rows]
				if isinstance(r, dict) and isinstance(r.get("medication"), str)
			}
			- checked_meds
		):
			med = get("Medication", name)
			linked = []
			for row in med.get("linked_items", []):
				item = get("Item", row["item"])
				linked.append(
					{
						"item": item["name"],
						"stock_uom": item.get("stock_uom"),
						"disabled": item.get("disabled", 0),
					}
				)
			saved_med = next((m for m in catalog.get("medications", []) if m["medication"] == name), {})
			result["catalog_checks"].append(
				{
					"medication": name,
					"disabled": med.get("disabled", 0),
					"linked_items": linked,
					"saved_item_codes_match_live": sorted(saved_med.get("drug_codes", []))
					== sorted(i["item"] for i in linked if not i["disabled"]),
				}
			)
			checked_meds.add(name)
		if draft["name"] == "tp1bkmc697":
			live_catalog = copy.deepcopy(catalog)
			for definition in live_catalog.get("dosage_definitions", []):
				if definition["name"] not in {
					row.get("dosage") for row in [*proposal["items"], *baseline_rows]
				}:
					continue
				dosage = get("Prescription Dosage", definition["name"])
				definition["schedule"] = [
					{key: row.get(key) for key in ("strength", "strength_time")}
					for row in dosage.get("dosage_strength", [])
				]
			result["primary_replay"] = mock_primary(context, live_catalog, proposal)
		result["failed_drafts"].append(summary)
	result["request_count"] = len(calls)
	result["requests_by_doctype"] = dict(Counter(calls))
	result["clinical_writes"] = 0
	return result


def mock_primary(context, catalog, proposal):
	"""Artificial counts for software tests only; never creates a clinical prescription."""
	baseline = repeat_baseline(context)
	old = next(s for s in context["previous"] if s["id"] == baseline["source_id"])
	permitted = {m["medication"]: m for m in catalog["medications"]}
	rows = []
	defaults = []
	for historical in old["prescriptions"]:
		name = historical["medication"]
		medicine = permitted[name]
		code = prescriptions.resolve_drug_code(historical, catalog)
		if not code:
			return {"status": "blocked by ambiguous linked Item", "medication": name}
		units = medicine["drug_code_uoms"][code]
		unit = "PCS" if "PCS" in units else "Nos"
		rows.append(
			{
				"medication_class": historical["medication_class"],
				"medication": name,
				"drug_code": code,
				"dosage": historical["dosage"],
				"period": historical["period"],
				"dosage_form": historical["dosage_form"],
				"instruction": historical.get("comment") or historical.get("sr_drug_instruction") or "",
				"dispensing_quantity": 1,
				"dispensing_uom": unit,
				"source_ids": [old["id"]],
				"rationale": "Software replay of supplied baseline",
			}
		)
		defaults.append(
			{
				key: rows[-1][key]
				for key in ("medication", "drug_code", "period", "dispensing_quantity", "dispensing_uom")
			}
		)
	catalog = copy.deepcopy(catalog)
	catalog["rules"] = effective_rules({"quantity_defaults": defaults})
	valid = {
		"outcome": "draft",
		"items": rows,
		"summary": "Software-only repeat mock",
		"instruction": "",
		"warnings": [],
		"missing_information": [],
	}
	findings = prescriptions.collect_issues(valid, catalog, history.source_ids(context), 50, context)
	if findings:
		return {
			"status": "baseline replay requires reconciliation",
			"issues": [
				{k: v for k, v in issue.items() if k in ("row", "field", "reason")} for issue in findings
			],
		}
	assert prescriptions.validate_for_review(valid, catalog, history.source_ids(context), 50, context)[0][
		"items"
	] == without_dispensing_quantity(rows)
	changed_context = copy.deepcopy(context)
	row = rows[0]
	changed_context["current"]["instruction"] = f"Send {row['medication']} - 3 {row['dispensing_uom']}"
	row["dispensing_quantity"] = 3
	row["source_ids"].append(context["current"]["id"])
	# Drops have a fixed one-pack form rule. The retired dispensing count cannot override it.
	assert any(
		i["field"] == "current_order" and i.get("expected_value") == 1
		for i in prescriptions.collect_issues(
			valid, catalog, history.source_ids(changed_context), 50, changed_context
		)
	)
	changed_context["current"]["instruction"] = f"Send {row['medication']} - 1 {row['dispensing_uom']}"
	prescriptions.validate_complete(valid, catalog, history.source_ids(changed_context), 50, changed_context)
	row["dispensing_quantity"] = 2
	assert not any(
		i["field"] == "dispensing_quantity"
		for i in prescriptions.collect_issues(
			valid, catalog, history.source_ids(changed_context), 50, changed_context
		)
	)
	row["dispensing_quantity"] = 3
	row["drug_code"] = "NOT-A-LINKED-ITEM"
	assert any(
		i["field"] == "drug_code"
		for i in prescriptions.collect_issues(
			valid, catalog, history.source_ids(changed_context), 50, changed_context
		)
	)
	return {
		"status": "passed",
		"baseline_repeat": "accepted",
		"explicit_count_3_against_fixed_drop_rule": "rejected",
		"explicit_count_1_matches_fixed_drop_rule": "accepted",
		"retired_count_2": "ignored",
		"wrong_item": "rejected",
		"counts_are_synthetic": True,
	}


if __name__ == "__main__":
	try:
		print(json.dumps(run(), indent=2))
	except (requests.RequestException, DraftError) as exc:
		raise SystemExit(f"Read-only replay stopped: {type(exc).__name__}") from None
