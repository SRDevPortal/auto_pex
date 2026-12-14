"""GET-only local replay of Bharat's failed syrup draft; no stored clinical snapshots.

From bench: env/bin/python apps/auto_pex/auto_pex/tests/replay_bharat_forms_readonly.py
Does not call a model, regenerate, approve, print remotely, or change any remote record.
"""

import copy
import json
import re
from pathlib import Path
from urllib.parse import quote

import requests

from auto_pex.ai import history, prescriptions
from auto_pex.ai.print_formats import patch_directions


def run():
	env = (Path(__file__).resolve().parents[4] / ".env.local").read_text()
	match = re.search(
		r"(?im)^baseurl\s*=\s*https://bhomeo\.buopso\.net/?\s*\r?\n\s*authorization\s*=\s*(token\s+[^\r\n]+)",
		env,
	)
	if not match:
		raise RuntimeError("Bharat credential section not found")
	with requests.Session() as session:
		session.headers["Authorization"] = match[1].strip()

		def get(kind, name):
			url = (
				"https://bhomeo.buopso.net/api/resource/" + quote(kind, safe="") + "/" + quote(name, safe="")
			)
			response = session.get(url, timeout=30, allow_redirects=False)
			if response.status_code != 200:
				raise RuntimeError(f"Read-only {kind} request returned HTTP {response.status_code}")
			return response.json()["data"]

		draft = get("Auto Pex AI Draft", "6bj124cmr1")
		context = json.loads(draft.get("context_json") or "{}")
		catalog = json.loads(draft.get("catalog_json") or "{}")
		raw = json.loads(draft.get("original_response") or "{}")
		prepared, adjustments = prescriptions.prepare_proposal(raw, catalog, context)
		assert all("dispensing_quantity" not in row for row in prepared.get("items", []))
		issues = prescriptions.collect_issues(prepared, catalog, history.source_ids(context), 20, context)
		optional = copy.deepcopy(prepared)
		for row in optional.get("items", []):
			row.update(dispensing_quantity=0, dispensing_uom="")
		optional_issues = prescriptions.collect_issues(
			optional, catalog, history.source_ids(context), 20, context
		)
		print_format = get("Print Format", "Bharat Patient Encounter")
		return {
			"draft": draft["name"],
			"http_methods": ["GET"],
			"remote_writes": 0,
			"model_calls": 0,
			"prepared_rows_have_no_dispensing_quantity": True,
			"raw_row_count": len(raw.get("items", [])),
			"prepared_rows": [
				{key: row.get(key) for key in ("medication", "dosage")} for row in prepared.get("items", [])
			],
			"directions_preserved": all(
				any(
					old.get("medication") == row.get("medication")
					and old.get("instruction") == row.get("instruction")
					for old in raw.get("items", [])
				)
				for row in prepared.get("items", [])
			),
			"adjustment_count": len(adjustments),
			"validation_issue_fields": [issue["field"] for issue in issues],
			"optional_dispensing_issue_fields": [issue["field"] for issue in optional_issues],
			"live_print_directions_patch_needed": patch_directions(print_format["html"])
			!= print_format["html"],
		}


if __name__ == "__main__":
	print(json.dumps(run(), indent=2))
