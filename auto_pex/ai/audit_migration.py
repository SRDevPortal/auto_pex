"""Bounded, reversible audit migration. Run with bench execute on the intended site.

Dry-run by default. Active workers are skipped. No source records or approvals change.
The caller commits the transaction; every draft has its own rollback savepoint.
"""

import json

import frappe

from auto_pex.ai import audit_storage as audit


def _check(limit, dry_run):
	if frappe.session.user != "Administrator":
		frappe.throw("Run audit storage maintenance as Administrator.", frappe.PermissionError)
	if type(limit) is not int or not 1 <= limit <= 500 or type(dry_run) is not bool:
		raise ValueError("Use an integer limit from 1 to 500 and a Boolean dry_run.")


def _filters(version, draft_names):
	filters = {"audit_storage_version": version, "status": ["not in", ["Queued", "Generating"]]}
	if draft_names is not None:
		if (
			not isinstance(draft_names, list)
			or len(draft_names) > 500
			or not all(isinstance(n, str) and n for n in draft_names)
		):
			raise ValueError("draft_names must be a list of at most 500 draft IDs.")
		filters["name"] = ["in", draft_names]
	return filters


def migrate(limit=50, dry_run=True, draft_names=None):
	_check(limit, dry_run)
	names = frappe.get_all(
		audit.DRAFT,
		filters=_filters(0, draft_names),
		pluck="name",
		order_by="creation, name",
		limit_page_length=limit,
	)
	result = {
		"dry_run": dry_run,
		"candidates": len(names),
		"migrated": 0,
		"inline_bytes": 0,
		"version_bytes": 0,
		"errors": [],
	}
	for name in names:
		frappe.db.savepoint("auto_pex_audit_migration")
		try:
			doc = frappe.get_doc(audit.DRAFT, name, for_update=not dry_run)
			if doc.status in ("Queued", "Generating") or doc.audit_storage_version == 1:
				continue
			before = {field: doc.get(field) for field in audit.FIELDS}
			result["inline_bytes"] += sum(len((v or "").encode()) for v in before.values())
			versions = frappe.get_all(
				"Version", filters={"ref_doctype": audit.DRAFT, "docname": name}, fields=["name", "data"]
			)
			result["version_bytes"] += sum(len((r.data or "").encode()) for r in versions)
			if dry_run:
				continue
			audit.compact(doc)
			for field, text in before.items():
				if text and audit.read_text(doc, field) != text:
					raise ValueError("Audit round-trip verification failed")
			# Preserve chronology, status, reviewed rows and all fingerprint values.
			doc.db_update()
			result["migrated"] += 1
		except Exception as exc:
			frappe.db.rollback(save_point="auto_pex_audit_migration")
			result["errors"].append(
				{
					"draft": name,
					"error_type": type(exc).__name__,
					"error": "Migration failed; this draft was rolled back without discarding evidence.",
				}
			)
	return result


def restore(limit=50, dry_run=True, draft_names=None):
	"""Restore inline fields and original Version bytes before rolling back app code.

	Shared snapshots remain intact; no deletion or garbage collection is performed.
	The optimized app packs evidence again on the next normal draft save.
	"""
	_check(limit, dry_run)
	names = frappe.get_all(
		audit.DRAFT,
		filters=_filters(1, draft_names),
		pluck="name",
		order_by="creation, name",
		limit_page_length=limit,
	)
	result = {"dry_run": dry_run, "candidates": len(names), "restored": 0, "errors": []}
	for name in names:
		frappe.db.savepoint("auto_pex_audit_restore")
		try:
			doc = frappe.get_doc(audit.DRAFT, name, for_update=not dry_run)
			if doc.status in ("Queued", "Generating") or doc.audit_storage_version != 1:
				continue
			texts = {field: audit.read_text(doc, field) for field in audit.FIELDS}
			versions = []
			for row in frappe.get_all(
				"Version", filters={"ref_doctype": audit.DRAFT, "docname": name}, fields=["name", "data"]
			):
				data = json.loads(row.data or "{}")
				if data.get("auto_pex_archive"):
					versions.append((row.name, audit.fetch(data["auto_pex_archive"], "version", doc.patient)))
			if dry_run:
				continue
			for field, text in texts.items():
				doc.set(field, text or None)
				doc.set(audit.FIELDS[field], None)
			doc.audit_storage_version = 0
			doc.db_update()
			for version, text in versions:
				frappe.db.set_value("Version", version, "data", text, update_modified=False)
			result["restored"] += 1
		except Exception:
			frappe.db.rollback(save_point="auto_pex_audit_restore")
			result["errors"].append({"draft": name, "error": "Restore failed; this draft was rolled back."})
	return result
