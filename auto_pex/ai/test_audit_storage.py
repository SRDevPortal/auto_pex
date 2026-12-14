"""Storage integrity, lightweight projections and permission regressions."""

import copy
import json
from unittest.mock import MagicMock, patch

import frappe

from auto_pex.ai import audit_storage as audit
from auto_pex.ai import history, workflow
from auto_pex.ai import test_followup as fixtures
from auto_pex.ai.schema import DraftError
from auto_pex.ai.test_followup import Base, Doc, catalog, context


class AuditStorageTests(Base):
	def test_exact_unicode_roundtrip_and_corrupt_or_oversized_payload_rejected(self):
		original = '{ "notes": "दिशा → unchanged", "spaces": "  preserved  " }'
		payload, digest, size = audit.encode(original)
		self.assertEqual(audit.decode(payload, digest, size), original)
		for args in ((payload, "wrong", size), (payload, digest, size + 1), ("bad-base64", digest, size)):
			with self.assertRaises(DraftError):
				audit.decode(*args)
		with patch.object(audit, "MAX_BYTES", 5):
			with self.assertRaises(DraftError):
				audit.decode(payload, digest, size)
			with self.assertRaises(DraftError):
				audit.encode(original)

	def test_review_projection_keeps_order_baseline_and_failures_without_catalog_or_old_reports(self):
		clinical = context()
		clinical["previous"][0]["id"] = "BASELINE"
		clinical["previous"].append(
			{
				"id": "OLD",
				"date": "2025-01-01",
				"docstatus": 1,
				"notes": {"sr_notes": "large old note " * 10000},
				"prescriptions": [{"medication": "OLDER"}],
			}
		)
		clinical["report_extractions"] = [{"result": {"pages": [{"text": "large clinical report " * 10000}]}}]
		clinical["proposal_validation"] = {
			"repeat_baseline": {"source_id": "BASELINE"},
			"issues": [{"field": "source_ids", "reason": "Check source"}],
		}
		doc = Doc(
			modified="v1",
			patient="P",
			items=[],
			context_json=json.dumps(clinical),
			catalog_json=json.dumps(
				{"prescription_policy": {"form_rules": []}, "medications": ["large catalog" * 10000]}
			),
			original_response=json.dumps(fixtures.proposal()),
		)
		projection = audit.review_projection(doc)
		shown = json.loads(projection["context_json"])
		self.assertEqual(shown["current"], clinical["current"])
		self.assertEqual(shown["previous"][0]["prescriptions"], clinical["previous"][0]["prescriptions"])
		self.assertTrue(shown["previous"][1]["has_prescription"])
		self.assertNotIn("notes", shown["previous"][1])
		self.assertTrue(shown["history_deferred"])
		self.assertIn("Check source", projection["context_json"])
		self.assertNotIn("large catalog", projection["catalog_json"])
		self.assertLess(len(json.dumps(projection)), len(doc.context_json) // 10)
		full = audit.review_projection(doc, full=True)
		self.assertEqual(json.loads(full["context_json"]), clinical)
		self.assertNotIn("large catalog", full["catalog_json"])

	def test_permission_list_uses_small_indexes_and_checks_shared_sources_once_per_request(self):
		rows = [
			frappe._dict(name=n, encounter="E", patient="P", audit_storage_version=1) for n in ("D1", "D2")
		]
		refs = [
			frappe._dict(draft=n, source_doctype="File", source_name="PRIVATE", require_exists=1)
			for n in ("D1", "D2")
		]

		def get_all(kind, **kw):
			self.assertNotIn("context_json", kw["fields"])
			return rows if kind == workflow.DRAFT else refs

		with (
			patch.object(frappe, "get_list", return_value=["E"]),
			patch.object(frappe, "get_all", side_effect=get_all),
			patch.object(frappe, "has_permission", return_value=True) as permission,
			patch.object(audit, "fetch", side_effect=AssertionError("List must not decompress evidence")),
		):
			self.db.escape.side_effect = lambda value: repr(value)
			self.assertIn("D1", workflow.draft_query("reviewer"))
			self.assertEqual(permission.call_count, 3)  # encounter, patient, one shared File
			permission.side_effect = lambda kind, *a, **k: kind != "File"
			self.assertEqual(workflow.draft_query("reviewer"), "1=0")

	def test_detail_denial_happens_before_loading_evidence(self):
		doc = Doc(name="DRAFT", check_permission=MagicMock(side_effect=frappe.PermissionError))
		with (
			patch.object(frappe, "get_doc", return_value=doc),
			patch.object(audit, "fetch") as fetch,
			self.assertRaises(frappe.PermissionError),
		):
			audit.get_detail("DRAFT", "context_json")
		fetch.assert_not_called()

	def test_historical_event_cannot_be_read_through_another_draft(self):
		doc = Doc(name="DRAFT", patient="P")
		with (
			patch.object(audit, "checked_draft", return_value=doc),
			patch.object(frappe, "get_doc", return_value=Doc(ref_doctype=workflow.DRAFT, docname="OTHER")),
			patch.object(frappe, "throw", side_effect=frappe.PermissionError),
			self.assertRaises(frappe.PermissionError),
		):
			audit.get_detail("DRAFT", version="EVENT")

	def test_historical_detail_resolves_compact_references_and_legacy_archives(self):
		doc = Doc(name="DRAFT", patient="P")
		for changes, archived in (
			([["context_snapshot", "OLD", "NEW"]], False),
			([["context_json", "old evidence", "new evidence"]], True),
		):
			original = json.dumps({"changed": changes})
			version = Doc(
				ref_doctype=workflow.DRAFT,
				docname="DRAFT",
				data=json.dumps({"auto_pex_archive": "ARCHIVE"}) if archived else original,
			)
			with (
				patch.object(audit, "checked_draft", return_value=doc),
				patch.object(frappe, "get_doc", return_value=version),
				patch.object(
					audit,
					"fetch",
					side_effect=lambda name, *a: {
						"ARCHIVE": original,
						"OLD": "old evidence",
						"NEW": "new evidence",
					}[name],
				),
			):
				result = audit.get_detail("DRAFT", field="context_json", version="EVENT")
				self.assertEqual(
					json.loads(result["text"]), {"before": "old evidence", "after": "new evidence"}
				)
				self.assertIn(
					"did not change", audit.get_detail("DRAFT", field="catalog_json", version="EVENT")["text"]
				)

	def test_approval_reads_compressed_evidence_and_preserves_existing_validation(self):
		doc, config, clinical, draft = fixtures.WorkflowTests.make_review(self)
		draft.patient = doc.patient
		draft.context_json = json.dumps(clinical)
		draft.catalog_json = json.dumps(catalog())
		stored = {}
		for field, ref in audit.FIELDS.items():
			if draft.get(field):
				stored[field] = audit.encode(draft.get(field))
				setattr(draft, ref, field)
				setattr(draft, field, None)
		original = copy.deepcopy(clinical)
		self.db.get_value.return_value = "PRACTITIONER"
		with (
			patch.object(audit, "fetch", side_effect=lambda name, kind, patient: audit.decode(*stored[kind])),
			patch.object(workflow, "_review_document", return_value=draft),
			patch.object(workflow, "get_settings", return_value=config),
			patch.object(history, "fetch_history", return_value=clinical),
			patch.object(history, "medication_catalog", return_value=catalog()),
			patch.object(
				frappe,
				"get_doc",
				side_effect=lambda kind, *a, **k: doc if kind == "Patient Encounter" else draft,
			),
			patch.object(frappe, "get_meta", return_value=MagicMock()),
			patch.object(workflow, "now_datetime", return_value="now"),
		):
			self.assertEqual(workflow.approve_draft("DRAFT", "v1")["status"], "Approved")
			self.assertEqual(len(doc.drug_prescription), 1)
			self.assertEqual(doc.drug_prescription[0]["drug_code"], "ITEM-1")
			self.assertNotIn("auto_pex_dispensing_quantity", doc.drug_prescription[0])
		self.assertEqual(clinical, original)
