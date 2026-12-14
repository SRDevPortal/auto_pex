"""Real transactional storage/migration/Version checks; fixtures are always rolled back."""

import json
from unittest.mock import patch
from uuid import uuid4

import frappe

from auto_pex.ai import audit_migration, workflow
from auto_pex.ai import audit_storage as audit
from auto_pex.ai.test_followup import catalog, context, proposal


def run():
	prefix = "AUTO-PEX-AUDIT-" + uuid4().hex[:10]
	frappe.db.savepoint("auto_pex_audit_smoke")
	try:
		patient = frappe.get_doc(
			{
				"doctype": "Patient",
				"name": prefix,
				"patient_name": "Synthetic audit patient",
				"first_name": "Synthetic",
			}
		)
		patient.db_insert()
		encounter = frappe.get_doc(
			{
				"doctype": "Patient Encounter",
				"name": prefix,
				"patient": prefix,
				"encounter_date": "2026-12-01",
			}
		)
		encounter.db_insert()
		clinical = context()
		clinical["patient_history"]["medical_history"] = "Synthetic historical detail " * 5000
		configuration = json.dumps({"test": prefix, "instructions": "Synthetic policy statement " * 6000})
		texts = {
			"context_json": json.dumps(clinical),
			"catalog_json": json.dumps(catalog()),
			"configuration_json": configuration,
			"input_snapshot": '{ "unchanged": true }',
			"original_response": json.dumps(proposal()),
			"usage_json": '{"tokens": 12}',
		}

		def document(name):
			return frappe.get_doc(
				{
					"doctype": audit.DRAFT,
					"name": name,
					"encounter": prefix,
					"patient": prefix,
					"status": "Ready",
					"summary": "Synthetic",
					"instruction": "Reviewed instructions",
					"input_hash": "unchanged-input",
					"settings_hash": "unchanged-settings",
					"context_hash": "unchanged-context",
					**texts,
				}
			)

		fresh = document(prefix + "-NEW")
		with workflow.service_write():
			fresh.insert(ignore_permissions=True)
		assert fresh.audit_storage_version == 1
		assert all(not fresh.get(field) for field in audit.FIELDS)
		for field, text in texts.items():
			assert audit.read_text(fresh, field) == text
		twin = document(prefix + "-TWIN")
		with workflow.service_write():
			twin.insert(ignore_permissions=True)
		assert twin.configuration_snapshot == fresh.configuration_snapshot
		assert twin.catalog_snapshot == fresh.catalog_snapshot
		assert twin.context_snapshot == fresh.context_snapshot
		assert frappe.db.count(audit.SNAPSHOT, {"name": fresh.configuration_snapshot}) == 1
		# Patient-specific content is never deduplicated across patients.
		assert audit.put("context_json", texts["context_json"], "OTHER-PATIENT") != fresh.context_snapshot
		try:
			audit.fetch(fresh.context_snapshot, "context_json", "OTHER-PATIENT")
		except frappe.ValidationError:
			pass
		else:
			raise AssertionError("Cross-patient snapshot read was accepted")
		# Service updates create compact reference diffs rather than repeated JSON.
		fresh.context_json = json.dumps({**clinical, "revision": "Synthetic revision " * 1000})
		with workflow.service_write():
			fresh.save(ignore_permissions=True)
		versions = frappe.get_all(
			"Version", filters={"ref_doctype": audit.DRAFT, "docname": fresh.name}, pluck="data"
		)
		assert versions and all("Synthetic revision" not in value for value in versions)
		assert any("context_snapshot" in value for value in versions)
		# Keep ordinary clinician edits tracked.
		with workflow.service_write():
			fresh.review_notes = "Synthetic doctor decision"
			fresh.save(ignore_permissions=True)
		versions = frappe.get_all(
			"Version", filters={"ref_doctype": audit.DRAFT, "docname": fresh.name}, pluck="data"
		)
		assert any("Synthetic doctor decision" in value for value in versions)
		# A normal reviewer save resolves compressed evidence before validating edits.
		with workflow.service_write():
			for values in proposal()["items"]:
				fresh.append("items", {**values, "source_ids": json.dumps(values["source_ids"])})
			fresh.flags.ignore_links = True  # Synthetic medication names, never real masters.
			fresh.save(ignore_permissions=True)
		fresh = frappe.get_doc(audit.DRAFT, fresh.name)
		fresh.flags.ignore_links = True
		fresh.review_notes = "Normal reviewer edit against compressed evidence"
		with patch("auto_pex.auto_pex.doctype.auto_pex_ai_draft.auto_pex_ai_draft.check_reviewer"):
			fresh.save(ignore_permissions=True)
		assert frappe.db.get_value(audit.DRAFT, fresh.name, "review_notes") == fresh.review_notes
		# Legacy migration keeps IDs, dates, fingerprints, approval and medicine rows.
		legacy = document(prefix + "-LEGACY")
		legacy.status = "Approved"
		legacy.reviewed_by = "Administrator"
		legacy.db_insert()
		row = legacy.append(
			"items",
			{"medication": "Synthetic medication", "dosage": "3 UNIT", "instruction": "Apply once a day"},
		)
		row.db_insert()
		old_context = json.dumps({"attached_reports": [{"file_id": prefix + "-OLD-FILE"}]})
		original_version = json.dumps(
			{
				"changed": [
					["context_json", old_context, texts["context_json"]],
					["configuration_json", None, configuration],
					["review_notes", "Before", "Doctor decision"],
				]
			},
			indent=2,
		)
		version = frappe.get_doc(
			{
				"doctype": "Version",
				"ref_doctype": audit.DRAFT,
				"docname": legacy.name,
				"data": original_version,
			}
		).insert(ignore_permissions=True)
		before = frappe.get_doc(audit.DRAFT, legacy.name).as_dict()
		preview = audit_migration.migrate(draft_names=[legacy.name])
		assert preview["candidates"] == 1 and preview["migrated"] == 0
		result = audit_migration.migrate(dry_run=False, draft_names=[legacy.name])
		assert result["migrated"] == 1 and not result["errors"], result
		packed = frappe.get_doc(audit.DRAFT, legacy.name)
		for key in (
			"name",
			"creation",
			"modified",
			"status",
			"reviewed_by",
			"items",
			"input_hash",
			"settings_hash",
			"context_hash",
		):
			assert packed.as_dict()[key] == before[key], key
		assert all(audit.read_text(packed, field) == text for field, text in texts.items())
		assert packed.configuration_snapshot == twin.configuration_snapshot
		archived = json.loads(frappe.db.get_value("Version", version.name, "data"))
		assert audit.fetch(archived["auto_pex_archive"], "version", prefix) == original_version
		assert archived["changed"] == [["review_notes", "Before", "Doctor decision"]]
		assert frappe.db.exists(audit.SOURCE, {"draft": legacy.name, "source_name": prefix + "-OLD-FILE"})
		assert audit_migration.migrate(dry_run=False, draft_names=[legacy.name])["candidates"] == 0
		after_bytes = sum(
			frappe.get_doc(audit.SNAPSHOT, packed.get(ref)).stored_bytes for ref in audit.FIELDS.values()
		)
		before_bytes = sum(len(text.encode()) for text in texts.values())
		assert after_bytes < before_bytes // 4
		restored = audit_migration.restore(dry_run=False, draft_names=[legacy.name])
		assert restored["restored"] == 1 and not restored["errors"]
		legacy = frappe.get_doc(audit.DRAFT, legacy.name)
		assert all(legacy.get(field) == text for field, text in texts.items())
		assert frappe.db.get_value("Version", version.name, "data") == original_version
		assert legacy.modified == before["modified"]
		# A broken legacy context must never be cleared by a partial migration.
		bad = document(prefix + "-BROKEN")
		bad.context_json = "not valid json"
		bad.db_insert()
		failed = audit_migration.migrate(dry_run=False, draft_names=[bad.name])
		assert failed["errors"] and not failed["migrated"]
		assert frappe.db.get_value(audit.DRAFT, bad.name, "context_json") == "not valid json"
		assert not frappe.db.get_value(audit.DRAFT, bad.name, "audit_storage_version")
		# Integrity is enforced before use; snapshots cannot be edited through their controller.
		snapshot = frappe.get_doc(audit.SNAPSHOT, fresh.configuration_snapshot)
		snapshot.payload = "corrupt"
		try:
			snapshot.save(ignore_permissions=True)
		except frappe.PermissionError:
			pass
		else:
			raise AssertionError("An immutable snapshot was editable")
		return {
			"new_drafts_compacted": "passed",
			"deduplication_and_patient_scope": "passed",
			"compact_versions_and_clinician_history": "passed",
			"legacy_migration_idempotent_and_reversible": "passed",
			"historical_permission_sources_indexed": "passed",
			"failed_migration_preserves_original": "passed",
			"immutable_snapshots": "passed",
			"synthetic_inline_bytes": before_bytes,
			"synthetic_compressed_base64_bytes": after_bytes,
			"fixtures": "rolled back",
			"remote_writes": 0,
		}
	finally:
		frappe.db.rollback(save_point="auto_pex_audit_smoke")
