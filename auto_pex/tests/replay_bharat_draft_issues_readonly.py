"""Replay reported ERP drafts through local code; GET only, no model or clinical writes.

From bench: env/bin/python apps/auto_pex/auto_pex/tests/replay_bharat_draft_issues_readonly.py
Only compact diagnostic results are printed; full clinical snapshots are never saved.
"""

import copy
import json
import re
from pathlib import Path
from urllib.parse import quote

import requests

from auto_pex.ai import history, prescriptions
from auto_pex.ai.form_policy import directions
from auto_pex.ai.repeat import repeat_baseline
from auto_pex.ai.schema import ProposalValidationError


def selected_plan_mock(raw, catalog, context, reference):
	"""Explicitly mocked reviewer choice; never infer or write this selection in ERP."""
	clinical = copy.deepcopy(context)
	clinical["current"]["instruction"] = "Repeat prescription " + reference
	source = next(s for s in clinical["previous"] if s["id"] == reference and s["docstatus"] == 1)
	proposal = copy.deepcopy(raw)
	proposal.update(
		outcome="draft", summary="Continue the reviewer-selected submitted prescription.", items=[]
	)
	for old in source["prescriptions"]:
		row = {
			key: old.get(key) for key in ("medication", "medication_class", "dosage", "period", "dosage_form")
		}
		row.update(
			drug_code=prescriptions.resolve_drug_code(row, catalog),
			dispensing_quantity=0,
			dispensing_uom="",
			instruction=directions(old),
			source_ids=[reference],
			rationale="Continuation of the reviewer-selected submitted prescription.",
		)
		proposal["items"].append(row)
	prepared, _ = prescriptions.prepare_proposal(proposal, catalog, clinical)
	prescriptions.validate_complete(prepared, catalog, history.source_ids(clinical), 20, clinical)
	return {
		"mocked_reviewer_selection": True,
		"accepted_row_count": len(prepared["items"]),
		"medicines": [r["medication"] for r in prepared["items"]],
		"missing_dispensing_warnings": prepared["missing_information"],
		"global_instruction": prepared["instruction"],
		"validation": "passed",
	}


def run():
	env = (Path(__file__).resolve().parents[4] / ".env.local").read_text()
	match = re.search(
		r"(?im)^baseurl\s*=\s*https://bhomeo\.buopso\.net/?\s*\r?\n\s*authorization\s*=\s*(token\s+[^\r\n]+)",
		env,
	)
	if not match:
		raise RuntimeError("Bharat credential section not found")
	results = []
	with requests.Session() as session:
		session.headers["Authorization"] = match[1].strip()
		for name in ("6bj124cmr1", "bh9ecampav", "itd0iqga7t", "tp1bkmc697"):
			response = session.get(
				"https://bhomeo.buopso.net/api/resource/Auto%20Pex%20AI%20Draft/" + quote(name, safe=""),
				timeout=30,
				allow_redirects=False,
			)
			if response.status_code != 200:
				raise RuntimeError(f"Read-only draft request returned HTTP {response.status_code}")
			draft = response.json()["data"]
			context, catalog, raw = (
				json.loads(draft.get(field) or "{}")
				for field in ("context_json", "catalog_json", "original_response")
			)
			original = copy.deepcopy((context, catalog, raw))
			prepared, changes = prescriptions.prepare_proposal(raw, catalog, context)
			try:
				review, issues = prescriptions.validate_for_review(
					prepared, catalog, history.source_ids(context), 20, context
				)
				outcome = review["outcome"]
			except ProposalValidationError as exc:
				issues, outcome = exc.issues, "rejected"
			result = {
				"draft": name,
				"local_outcome": outcome,
				"issue_fields": sorted({i["field"] for i in issues}),
			}
			if name == "6bj124cmr1":
				assert not issues and len(prepared["items"]) == 1
				assert prepared["items"][0]["medication"] == "AL-KF (SYRUP) 125ML"
				result["excluded_medicines"] = [c["medication"] for c in changes if c["field"] == "items"]
				assert len(result["excluded_medicines"]) == 3
			elif name in ("bh9ecampav", "itd0iqga7t"):
				assert outcome == "unable_to_draft" and not review["items"]
				assert repeat_baseline(context)["mode"] == "unresolved_repeat"
				result["reference_choice_required"] = True
				if name == "itd0iqga7t":
					assert any(
						i["field"] == "source_ids" and "does not contain" in i["reason"] for i in issues
					)
					result["unsupported_lycopodium_reference_rejected"] = True
				result["selected_submitted_plan_mock"] = selected_plan_mock(
					raw, catalog, context, "HLC-ENC-2026-179152"
				)
			else:
				bl = next(r for r in prepared["items"] if r["medication"] == "BL-04 (DROP) 30 ML")
				assert bl["drug_code"] == "BL-04 (DROPS) 30ML"
				result["verified_bl04_item"] = bl["drug_code"]
				assert issues  # Fixing the Item must not bypass the draft's other evidence errors.
				result["selected_submitted_plan_mock"] = selected_plan_mock(
					raw, catalog, context, "HLC-ENC-2026-825519"
				)
			assert (context, catalog, raw) == original
			results.append(result)
		live = {}
		for kind, name in (("Medication", "BL-04 (DROP) 30 ML"), ("Item", "BL-04 (DROPS) 30ML")):
			response = session.get(
				"https://bhomeo.buopso.net/api/resource/" + quote(kind, safe="") + "/" + quote(name, safe=""),
				timeout=30,
				allow_redirects=False,
			)
			if response.status_code != 200:
				raise RuntimeError(f"Read-only {kind} request returned HTTP {response.status_code}")
			live[kind] = response.json()["data"]
		assert not live["Medication"].get("disabled") and not live["Item"].get("disabled")
		assert live["Item"]["name"] in {r["item"] for r in live["Medication"]["linked_items"]}
	return {
		"http_get_requests": 6,
		"live_bl04_link_verified": True,
		"remote_writes": 0,
		"model_calls": 0,
		"results": results,
	}


if __name__ == "__main__":
	print(json.dumps(run(), indent=2))
