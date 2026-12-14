"""Read live approval prerequisites and replay attachments with a simulated payment tag.

GET only. Real PDF bytes are parsed locally; provider calls and payment-purpose tagging
are mocked. This does not log in as the doctor, approve a live draft or change any File.
"""

import io
import json
import re
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import quote

import requests
from pypdf import PdfReader

from auto_pex.ai import reports, storage, test_report_scope
from auto_pex.ai.schema import DraftError


def run():
	m = re.search(
		r"(?im)^baseurl\s*=\s*https://bhomeo\.buopso\.net/?\s*\r?\n\s*authorization\s*=\s*(token\s+[^\r\n]+)",
		(Path(__file__).resolve().parents[4] / ".env.local").read_text(),
	)
	if not m:
		raise RuntimeError("Bharat credential section not found")
	with requests.Session() as s:
		s.headers["Authorization"] = m[1].strip()

		def get(kind, name=None, **params):
			r = s.get(
				"https://bhomeo.buopso.net/api/resource/"
				+ quote(kind, safe="")
				+ ("/" + quote(name, safe="") if name else ""),
				params=params,
				timeout=30,
				allow_redirects=False,
			)
			if r.status_code != 200:
				return {"read_http_status": r.status_code}
			return r.json()["data"]

		config = get("Auto Pex AI Settings", "Auto Pex AI Settings")
		print(
			json.dumps(
				{
					"approved_status": config.get("approved_status"),
					"quantity_defaults_count": len(config.get("quantity_defaults") or []),
				}
			)
		)
		doctors = get(
			"Healthcare Practitioner",
			fields=json.dumps(["name", "practitioner_name", "user_id"]),
			filters=json.dumps([["practitioner_name", "like", "%Jayshree%"]]),
			limit_page_length=10,
		)
		if isinstance(doctors, list):
			for doc in doctors:
				user = get("User", doc["user_id"]) if doc.get("user_id") else {}
				print(
					json.dumps(
						{
							"practitioner": doc.get("practitioner_name"),
							"linked_user_present": bool(doc.get("user_id")),
							"user_enabled": user.get("enabled"),
							"reviewer_role_present": any(
								r.get("role") == "Auto Pex AI Reviewer" for r in user.get("roles", [])
							),
							"user_read_http_status": user.get("read_http_status"),
						}
					)
				)
		else:
			print(json.dumps({"practitioner_lookup": doctors}))
		for name in ("c0cff253dd", "db34cf0c08"):
			doc = get("File", name)
			parent = (
				get("Patient Encounter", doc["attached_to_name"])
				if doc.get("attached_to_doctype") == "Patient Encounter"
				else {}
			)
			print(
				json.dumps(
					{
						"file": name,
						"purpose": doc.get("auto_pex_attachment_purpose"),
						"extension": Path(doc.get("file_name") or "").suffix,
						"parent_type": doc.get("attached_to_doctype"),
						"attached_to_field": doc.get("attached_to_field"),
						"matches_payment_row_url": any(
							row.get("mmp_payment_proof") == doc.get("file_url")
							for row in parent.get("enc_multi_payments", [])
						),
						"payment_row_count": len(parent.get("enc_multi_payments", [])),
						"read_http_status": doc.get("read_http_status"),
					}
				)
			)
			if name == "db34cf0c08" and storage._interakt_source(doc.get("file_url") or ""):
				try:
					content = storage.read_external(doc["file_url"], reports.MAX_FILE_BYTES)
					mime, pages = reports.inspect_file(content)
					reader = PdfReader(io.BytesIO(content))
					print(
						json.dumps(
							{
								"clinical_pdf_download": "passed",
								"mime": mime,
								"pages": pages,
								"embedded_text_present": any(
									bool(p.extract_text().strip()) for p in reader.pages
								),
								"model_calls": 0,
							}
						)
					)
					extracted = {
						"pages": [
							{
								"page": i,
								"readable": bool(page.extract_text().strip()),
								"text": page.extract_text(),
								"uncertainties": [],
							}
							for i, page in enumerate(reader.pages, 1)
						]
					}
					outcome = unittest.TestResult()
					with (
						patch.object(test_report_scope, "pdf", return_value=content),
						patch.object(test_report_scope, "extraction", return_value=extracted),
					):
						test_report_scope.ReportScopeTests(
							"test_mixed_attachment_workflow_generates_review_draft_or_names_failed_pdf"
						).run(outcome)
					assert outcome.wasSuccessful(), "Local mixed-attachment replay failed"
					print(
						json.dumps(
							{
								"mixed_attachment_generation_mock": "passed",
								"pdf_bytes": "downloaded genuine clinical PDF",
								"extraction": "local PDF text extraction; model mocked",
								"payment_purpose": "Payment Proof simulated locally; live tag still missing",
								"payment_downloaded_by_worker": False,
								"remote_writes": 0,
							}
						)
					)
				except DraftError as exc:
					print(json.dumps({"clinical_pdf_download": "blocked", "reason": str(exc)}))


if __name__ == "__main__":
	run()
