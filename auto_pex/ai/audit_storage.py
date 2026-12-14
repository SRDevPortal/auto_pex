"""Private, content-addressed audit evidence. Drafts retain only references.

Snapshots live in the same transactional database, gzip-compressed and base64 encoded.
They are never exposed through a File URL or a directly readable DocType.
"""

import base64
import copy
import gzip
import hashlib
import io
import json
from contextlib import contextmanager

import frappe

from auto_pex.ai.schema import DraftError

SNAPSHOT = "Auto Pex AI Audit Snapshot"
SOURCE = "Auto Pex AI Audit Source"
DRAFT = "Auto Pex AI Draft"
FIELDS = {
	"context_json": "context_snapshot",
	"catalog_json": "catalog_snapshot",
	"configuration_json": "configuration_snapshot",
	"input_snapshot": "encounter_snapshot_ref",
	"original_response": "response_snapshot",
	"usage_json": "usage_snapshot",
}
MAX_BYTES = 32 * 1024 * 1024
SHARED = {"configuration_json", "catalog_json"}


def dumps(value):
	return json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)


@contextmanager
def internal_write():
	previous = frappe.flags.auto_pex_audit_write
	frappe.flags.auto_pex_audit_write = True
	try:
		yield
	finally:
		frappe.flags.auto_pex_audit_write = previous


def encode(text):
	if not isinstance(text, str):
		raise DraftError("Audit evidence must be text.")
	raw = text.encode("utf-8")
	if len(raw) > MAX_BYTES:
		raise DraftError("Audit evidence exceeds the supported size; nothing was discarded.")
	return (
		base64.b64encode(gzip.compress(raw, mtime=0)).decode("ascii"),
		hashlib.sha256(raw).hexdigest(),
		len(raw),
	)


def decode(payload, digest, size):
	try:
		if not 0 <= size <= MAX_BYTES or len(payload) > 2 * MAX_BYTES:
			raise ValueError
		with gzip.GzipFile(fileobj=io.BytesIO(base64.b64decode(payload, validate=True))) as stream:
			raw = stream.read(MAX_BYTES + 1)
		if len(raw) != size or hashlib.sha256(raw).hexdigest() != digest:
			raise ValueError
		return raw.decode("utf-8")
	except (ValueError, OSError, EOFError, UnicodeError, TypeError):
		raise DraftError("Audit evidence failed its integrity check. Approval was stopped.") from None


def put(kind, text, patient):
	payload, digest, size = encode(text)
	scope = "shared" if kind in SHARED else "patient:" + str(patient)
	name = hashlib.sha256(dumps([kind, scope, digest]).encode()).hexdigest()
	if frappe.db.exists(SNAPSHOT, name):
		# Verify deduplicated evidence before discarding the inline copy.
		if fetch(name, kind, patient) != text:
			raise DraftError("Existing audit evidence does not match its content hash.")
		return name
	with internal_write():
		frappe.get_doc(
			{
				"doctype": SNAPSHOT,
				"name": name,
				"kind": kind,
				"scope": scope,
				"sha256": digest,
				"raw_bytes": size,
				"stored_bytes": len(payload),
				"payload": payload,
			}
		).insert(ignore_permissions=True, ignore_if_duplicate=True, set_name=name)
	return name


def fetch(name, kind, patient):
	row = frappe.get_doc(SNAPSHOT, name)
	scope = "shared" if kind in SHARED else "patient:" + str(patient)
	expected = hashlib.sha256(dumps([kind, scope, row.sha256]).encode()).hexdigest()
	if row.kind != kind or row.scope != scope or expected != name:
		raise DraftError("Audit evidence does not belong to this draft's scope.")
	return decode(row.payload, row.sha256, row.raw_bytes)


def read_text(doc, field):
	if field not in FIELDS:
		raise DraftError("Unknown audit field.")
	# Pending worker writes take precedence until before_save packs them atomically.
	if doc.get(field) is not None and doc.get(field) != "":
		return doc.get(field)
	ref = doc.get(FIELDS[field])
	return fetch(ref, field, doc.patient) if ref else ""


def read_json(doc, field):
	try:
		value = json.loads(read_text(doc, field) or "{}")
	except (TypeError, ValueError):
		raise DraftError("Saved audit evidence is not valid JSON.") from None
	return value


def context_sources(context):
	"""Compact permission dependencies, including all evidence retained in old versions."""
	from auto_pex.ai.investigations import SOURCE_FIELDS

	if not isinstance(context, dict):
		raise DraftError("Saved clinical context is invalid.")
	result = set()
	for source in context.get("previous", []):
		result.add(("Patient Encounter", source["id"], 0))
	for source in context.get("attached_reports", []):
		result.add(("File", source["file_id"], 1))
	if context.get("investigation_source") != "Remote read-only API":
		for source in context.get("investigations", []):
			if source.get("doctype") not in SOURCE_FIELDS:
				raise DraftError("Unknown clinical investigation source.")
			result.add((source["doctype"], source["name"], 1))
	return result


def index_sources(doc, context):
	for doctype, name, required in sorted(context_sources(context)):
		identity = hashlib.sha256(dumps([doc.name, doctype, name, required]).encode()).hexdigest()
		if not frappe.db.exists(SOURCE, identity):
			with internal_write():
				frappe.get_doc(
					{
						"doctype": SOURCE,
						"name": identity,
						"draft": doc.name,
						"source_doctype": doctype,
						"source_name": name,
						"require_exists": required,
					}
				).insert(
					ignore_permissions=True, ignore_links=True, ignore_if_duplicate=True, set_name=identity
				)


def archive_versions(doc):
	"""Preserve exact old Version data in compressed storage; retain compact clinician diffs."""
	for row in frappe.get_all(
		"Version", filters={"ref_doctype": DRAFT, "docname": doc.name}, fields=["name", "data"]
	):
		data = json.loads(row.data or "{}")
		if data.get("auto_pex_archive"):
			continue
		heavy = [change for change in data.get("changed", []) if change[0] in FIELDS]
		if not heavy:
			continue
		for field, old, new in heavy:
			if field == "context_json":
				for value in (old, new):
					if value:
						index_sources(doc, json.loads(value))
		ref = put("version", row.data, doc.patient)
		compact = {
			**data,
			"changed": [c for c in data.get("changed", []) if c[0] not in FIELDS],
			"auto_pex_archive": ref,
		}
		compact["auto_pex_audit_fields"] = [c[0] for c in heavy]
		frappe.db.set_value("Version", row.name, "data", dumps(compact), update_modified=False)


def compact(doc):
	"""Called before every real draft save; snapshot, index and draft changes commit together."""
	if not doc.get("audit_storage_version"):
		archive_versions(doc)
	for field, ref_field in FIELDS.items():
		text = doc.get(field)
		if text is not None and text != "":
			if field == "context_json":
				index_sources(doc, json.loads(text))
			ref = put(field, text, doc.patient)
			doc.set(ref_field, ref)
			doc.set(field, None)
	doc.audit_storage_version = 1


def private_permission(doc=None, user=None, ptype=None, **kwargs):
	return False


def private_query(user=None):
	return "1=0"


def checked_draft(name):
	doc = frappe.get_doc(DRAFT, name)
	doc.check_permission("read")
	# Also protect archived evidence during a rollback to legacy inline storage.
	if doc.get("audit_storage_version") != 1:
		from auto_pex.ai.workflow import _audit_source_allowed

		for row in frappe.get_all(
			SOURCE, filters={"draft": doc.name}, fields=["source_doctype", "source_name", "require_exists"]
		):
			if not _audit_source_allowed(
				row.source_doctype, row.source_name, frappe.session.user, required=bool(row.require_exists)
			):
				frappe.throw("Access to the saved source evidence is required.", frappe.PermissionError)
	return doc


def review_projection(doc, full=False):
	context = copy.deepcopy(read_json(doc, "context_json"))
	catalog = read_json(doc, "catalog_json")
	policy = catalog.get("prescription_policy") or read_json(doc, "configuration_json").get(
		"prescription_policy", {}
	)
	raw = read_json(doc, "original_response")
	if not full:
		validation = context.get("proposal_validation", {})
		baseline = (validation.get("repeat_baseline") or {}).get("source_id")
		previous = context.get("previous", [])
		if not any(r.get("id") == baseline for r in previous):
			submitted = sorted(
				[r for r in previous if r.get("docstatus") == 1 and r.get("prescriptions")],
				key=lambda r: (str(r.get("date", "")), str(r.get("created_at", ""))),
				reverse=True,
			)
			baseline = submitted[0]["id"] if submitted else None
		current_date = context.get("current", {}).get("date")
		selected = next((r for r in previous if r.get("id") == baseline), {})
		projected = []
		for record in previous:
			row = {k: record.get(k) for k in ("id", "date", "created_at", "encounter_type", "docstatus")}
			row["has_prescription"] = bool(record.get("prescriptions"))
			if record.get("id") == baseline:
				row["prescriptions"] = record.get("prescriptions", [])
			if record.get("date") == current_date or (
				selected.get("date")
				and record.get("date", "") >= selected["date"]
				and not record.get("prescriptions")
			):
				row.update(notes=record.get("notes", {}), instruction=record.get("instruction", ""))
			projected.append(row)
		context = {
			k: context[k] for k in ("current", "truncated", "failure", "proposal_validation") if k in context
		}
		context["previous"] = projected
		validation = context.get("proposal_validation", {})
		if doc.get("items"):
			validation.pop("proposal", None)
		context["history_deferred"] = True
	return {
		"modified": str(doc.modified),
		"context_json": dumps(context),
		"catalog_json": dumps({"prescription_policy": policy}),
		"original_response": dumps({"items": raw.get("items", [])} if not doc.get("items") else {}),
	}


@frappe.whitelist(methods=["GET"])
def get_review(name, full_history=0):
	doc = checked_draft(name)
	return review_projection(doc, full=bool(int(full_history)))


@frappe.whitelist(methods=["GET"])
def get_detail(name, field=None, version=None):
	doc = checked_draft(name)
	if version:
		row = frappe.get_doc("Version", version)
		if row.ref_doctype != DRAFT or row.docname != doc.name:
			frappe.throw("This audit event does not belong to the draft.", frappe.PermissionError)
		data = json.loads(row.data or "{}")
		original = (
			fetch(data["auto_pex_archive"], "version", doc.patient)
			if data.get("auto_pex_archive")
			else row.data
		)
		if field:
			if field not in FIELDS:
				raise DraftError("Unknown audit field.")
			for changed, old, new in json.loads(original or "{}").get("changed", []):
				if changed == field:
					return {"text": dumps({"before": old, "after": new})}
				if changed == FIELDS[field]:
					return {
						"text": dumps(
							{
								"before": fetch(old, field, doc.patient) if old else None,
								"after": fetch(new, field, doc.patient) if new else None,
							}
						)
					}
			return {"text": "This event did not change the selected evidence."}
		return {"text": original}
	return {"text": read_text(doc, field)}


@frappe.whitelist(methods=["GET"])
def get_events(name, start=0):
	doc = checked_draft(name)
	start = max(0, int(start))
	return frappe.get_all(
		"Version",
		filters={"ref_doctype": DRAFT, "docname": doc.name},
		fields=["name", "creation", "owner"],
		order_by="creation desc, name desc",
		limit_start=start,
		limit_page_length=20,
	)
