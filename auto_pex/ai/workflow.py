"""Draft lifecycle. Only these service methods may change lifecycle and audit fields."""

import json
from contextlib import contextmanager
from html import unescape

import frappe
from frappe.utils import add_to_date, now_datetime, strip_html

from auto_pex.ai import audit_storage, history, investigations, prescriptions, provider, reports
from auto_pex.ai.operational_policy import LIMITS, limit, policy, route
from auto_pex.ai.pasted_catalog import audit_configuration, validate_settings_content
from auto_pex.ai.repeat import repeat_baseline
from auto_pex.ai.schema import (
	NOTE_FIELDS,
	PROMPT_VERSION,
	TABLES,
	DraftError,
	encounter_snapshot,
	fingerprint,
	matches_route,
	validate_proposal,
)

DRAFT = "Auto Pex AI Draft"
SETTINGS = "Auto Pex AI Settings"
ROLE = "Auto Pex AI Reviewer"
EDITABLE = {"instruction", "items", "review_notes", "concerns_resolved"}
# Up to 20 report reads, one draft and three history requests, each with bounded retries.
GENERATION_TIMEOUT = LIMITS["generation_timeout_seconds"][0]


@contextmanager
def service_write():
	previous = frappe.flags.auto_pex_service_write
	frappe.flags.auto_pex_service_write = True
	try:
		yield
	finally:
		frappe.flags.auto_pex_service_write = previous


def get_settings():
	if not frappe.db.exists("DocType", SETTINGS):
		return None
	return frappe.get_single(SETTINGS)


@frappe.whitelist(methods=["GET"])
def encounter_actions(encounter):
	"""Return button visibility without exposing settings or credentials."""
	check_reviewer()
	doc = frappe.get_doc("Patient Encounter", encounter)
	doc.check_permission("read")
	settings = get_settings()
	return {
		"generate": bool(
			settings and settings.enabled and doc.docstatus == 0 and matches_route(doc, settings)
		),
		"view": bool(frappe.db.exists(DRAFT, {"encounter": doc.name})),
	}


def config_hash(settings):
	from auto_pex.ai.settings_policy import (
		BASE_PROMPT_FIELDS,
		PROMPT_FIELDS,
		REQUEST_FIELDS,
		potency_policy,
		prescription_policy,
		quantity_defaults,
	)

	# A prompt-policy change invalidates drafts and queued jobs created under the old policy.
	return fingerprint(
		{
			"prompt_version": PROMPT_VERSION,
			"settings": {
				key: settings.get(key)
				for key in (
					"enabled",
					"eligible_status",
					"review_status",
					"approved_status",
					"model",
					"history_source",
					"history_url",
					"history_days",
					"history_limit",
					"prescribing_constraints",
					"medicine_catalog",
					"max_medications",
					"additional_medications",
					"medication_rules",
					*PROMPT_FIELDS,
					*BASE_PROMPT_FIELDS,
					*REQUEST_FIELDS,
				)
			},
			"quantity_defaults": quantity_defaults(settings),
			"prescription_policy": prescription_policy(settings),
			"repeat_potency_policy": potency_policy(settings),
			"operational_policy": policy(settings),
		}
	)


def context_hash(context, catalog):
	# Our own review-status save changes modified/status, but not clinical content.
	clinical = json.loads(json.dumps(context, default=str))
	clinical.pop("report_extractions", None)
	clinical.pop("proposal_validation", None)
	clinical["current"].pop("modified", None)
	clinical["current"].pop("status", None)
	return fingerprint({"history": clinical, "catalog": catalog})


def check_reviewer(user=None):
	user = user or frappe.session.user
	if ROLE not in frappe.get_roles(user) or not frappe.db.get_value("User", user, "enabled"):
		frappe.throw("An enabled Auto Pex AI Reviewer is required.", frappe.PermissionError)


def assert_eligible(doc, settings, expected_status=None):
	if not settings or not settings.enabled:
		raise DraftError("AI follow-up generation is disabled.")
	if doc.get("submit_orders_on_save"):
		raise DraftError("Turn off Submit Orders on Save before using the AI draft workflow.")
	if doc.docstatus != 0 or not matches_route(doc, settings):
		raise DraftError(
			"A draft encounter matching the configured AI route is required: "
			+ " / ".join(route(settings).values())
		)
	if not any(unescape(strip_html(str(doc.get(field) or ""))).strip() for field in NOTE_FIELDS):
		raise DraftError("Current clinical notes are required before AI generation.")
	if doc.get("sr_encounter_status") != (expected_status or settings.eligible_status):
		raise DraftError("The encounter is no longer in the expected workflow status.")


def protects_prescription(doc):
	# Existing AI records remain protected even when the feature is disabled or route fields are edited.
	if (
		doc.get("name")
		and frappe.db.exists("DocType", DRAFT)
		and frappe.db.exists(DRAFT, {"encounter": doc.name})
	):
		return True
	settings = get_settings()
	return bool(settings and settings.enabled and matches_route(doc, settings))


def on_encounter_update(doc, method=None):
	if frappe.flags.auto_pex_service_write:
		return
	settings = get_settings()
	if not settings or not settings.enabled or not matches_route(doc, settings):
		return
	# Mark pending results stale immediately; remote changes are additionally checked before approval.
	pending = frappe.get_all(
		DRAFT,
		filters={"encounter": doc.name, "status": ["in", ["Queued", "Generating", "Ready", "Needs Review"]]},
		fields=["name", "input_hash", "expected_status"],
	)
	current_hash = fingerprint(encounter_snapshot(doc))
	for entry in pending:
		if entry.input_hash != current_hash or entry.expected_status != doc.get("sr_encounter_status"):
			with service_write():
				draft = frappe.get_doc(DRAFT, entry.name)
				draft.status = "Stale"
				draft.save(ignore_permissions=True)
	if not settings.auto_generate or not settings.automation_user:
		return
	try:
		expected = (
			settings.review_status if doc.get("sr_encounter_status") == settings.review_status else None
		)
		assert_eligible(doc, settings, expected)
	except DraftError:
		return
	# Run after commit; never do remote reads or change the initiating user's session inside save hooks.
	frappe.enqueue(
		"auto_pex.ai.workflow.auto_request",
		encounter=doc.name,
		user=settings.automation_user,
		enqueue_after_commit=True,
		queue="short",
	)


def auto_request(encounter, user):
	settings = get_settings()
	if not settings or not settings.auto_generate or settings.automation_user != user:
		return
	previous_user = frappe.session.user
	try:
		frappe.set_user(user)
		request_draft(encounter)
	except DraftError:
		# Encounter may have moved on between save and queue processing.
		pass
	finally:
		frappe.set_user(previous_user)


@frappe.whitelist(methods=["POST"])
def request_draft(encounter, regenerate=0):
	check_reviewer()
	settings = get_settings()
	if not settings or not settings.enabled:
		raise DraftError("AI follow-up generation is disabled.")
	validate_settings_content(settings, require_content=True)
	doc = frappe.get_doc("Patient Encounter", encounter, for_update=True)
	doc.check_permission("write")
	previous = frappe.get_all(
		DRAFT,
		filters={"encounter": doc.name},
		fields=["name", "status", "input_hash", "settings_hash", "context_hash"],
		order_by="creation desc",
		limit_page_length=1,
	)
	# Existing drafts may be replaced while the encounter is awaiting review.
	allowed_review = bool(previous) and doc.get("sr_encounter_status") == settings.review_status
	assert_eligible(doc, settings, settings.review_status if allowed_review else None)
	input_hash = fingerprint(encounter_snapshot(doc))
	if previous:
		last = previous[0]
		if last.status == "Approved":
			raise DraftError(
				"This encounter already has an approved AI prescription. Use a new follow-up encounter."
			)
		same_inputs = last.input_hash == input_hash and last.settings_hash == config_hash(settings)
		# A queued job has not consumed history yet. Generating jobs recheck their sources on completion.
		if last.status in ("Queued", "Generating") and same_inputs:
			return last.name
		if not int(regenerate) and same_inputs and last.status != "Stale":
			if last.context_hash:
				context = history.fetch_history(doc, settings)
				catalog = history.medication_catalog(context, settings)
				if last.context_hash == context_hash(context, catalog):
					return last.name
			elif last.status in ("Failed", "Rejected"):
				return last.name
		if last.status in ("Ready", "Needs Review", "Queued", "Generating"):
			with service_write():
				old = frappe.get_doc(DRAFT, last.name)
				old.status = "Stale"
				old.save(ignore_permissions=True)
	with service_write():
		draft = frappe.get_doc(
			{
				"doctype": DRAFT,
				"encounter": doc.name,
				"patient": doc.patient,
				"status": "Queued",
				"requested_by": frappe.session.user,
				"input_hash": input_hash,
				"input_snapshot": json.dumps(encounter_snapshot(doc), default=str),
				"settings_hash": config_hash(settings),
				"expected_status": doc.get("sr_encounter_status"),
				"model": settings.model,
				"prompt_version": PROMPT_VERSION,
			}
		).insert(ignore_permissions=True)
	frappe.enqueue(
		"auto_pex.ai.workflow.generate_draft",
		draft_name=draft.name,
		queue="long",
		timeout=limit(settings, "generation_timeout_seconds"),
		enqueue_after_commit=True,
		job_id="auto-pex-" + draft.name,
		deduplicate=True,
	)
	return draft.name


def _persist(draft):
	with service_write():
		draft.save(ignore_permissions=True)


def _current(draft, settings, doc):
	assert_eligible(doc, settings, draft.expected_status)
	if draft.input_hash != fingerprint(encounter_snapshot(doc)) or draft.settings_hash != config_hash(
		settings
	):
		raise DraftError("Encounter data or AI settings changed. Regenerate the draft.")


def generate_draft(draft_name):
	"""Background-only entry point. Network calls run outside row locks and transactions."""
	initial = frappe.get_doc(DRAFT, draft_name)
	previous_user = frappe.session.user
	stage = "authorization"
	configuration = None
	try:
		frappe.set_user(initial.requested_by)
		check_reviewer()
		with frappe.cache.lock(
			"auto-pex-generation:" + draft_name,
			timeout=limit(get_settings(), "generation_timeout_seconds") + 120,
			blocking_timeout=1,
		):
			draft = frappe.get_doc(DRAFT, draft_name)
			if draft.status != "Queued":
				return
			settings = get_settings()
			doc = frappe.get_doc("Patient Encounter", draft.encounter)
			doc.check_permission("write")
			stage = "configuration"
			if settings:
				configuration = audit_configuration(settings, provider.instructions_for(settings))
				draft.configuration_json = configuration
			_current(draft, settings, doc)
			draft.status = "Generating"
			_persist(draft)
			frappe.db.commit()

			def persist_context(value):
				nonlocal stage
				stage = "attachment_validation"
				draft.context_json = json.dumps(value, default=str)
				_persist(draft)
				frappe.db.commit()

			stage = "history"
			context = history.fetch_history(doc, settings, persist_context=persist_context)
			stage = "catalog_validation"
			validate_settings_content(settings, require_content=True)
			catalog = history.medication_catalog(context, settings)
			digest = context_hash(context, catalog)
			# Persist source evidence before calling the model, so failures are reviewable.
			draft.context_json = json.dumps(context, default=str)
			draft.catalog_json = json.dumps(catalog, default=str)
			draft.context_hash = digest
			_persist(draft)
			frappe.db.commit()

			def persist_reports():
				draft.context_json = json.dumps(context, default=str)
				_persist(draft)
				frappe.db.commit()

			stage = "report_extraction"
			reports.extract(context, settings, persist_reports)
			if context.get("attached_reports"):
				stage = "source_revalidation"
				frappe.db.rollback()
				fresh_doc = frappe.get_doc("Patient Encounter", draft.encounter)
				_current(draft, get_settings(), fresh_doc)
				fresh_context = history.fetch_history(fresh_doc, settings)
				if digest != context_hash(fresh_context, history.medication_catalog(fresh_context, settings)):
					raise DraftError(
						"Clinical records or reports changed while reports were read. Regenerate the draft."
					)
				frappe.db.rollback()
			stage = "generation"
			proposal, response_id, usage = provider.generate(context, catalog, settings)
			# Preserve the exact provider output before any preparation or validation can fail.
			draft.original_response = json.dumps(proposal)
			draft.response_id, draft.usage_json = response_id, json.dumps(usage)
			_persist(draft)
			frappe.db.commit()
			stage = "proposal_validation"
			proposal, adjustments = prescriptions.prepare_proposal(proposal, catalog, context)
			validation = {
				"proposal": proposal,
				"adjustments": adjustments,
				"issues": [],
				"repeat_baseline": repeat_baseline(context, catalog),
			}
			context["proposal_validation"] = validation
			draft.context_json = json.dumps(context, default=str)
			_persist(draft)
			frappe.db.commit()
			proposal, validation["issues"] = prescriptions.validate_for_review(
				proposal, catalog, history.source_ids(context), settings.max_medications, context=context
			)
			validation["outcome"] = proposal["outcome"]
			validation["missing_information"] = proposal["missing_information"]
			# Use fresh DB reads after the external request (MariaDB repeatable-read snapshot).
			stage = "source_revalidation"
			frappe.db.rollback()
			fresh_doc = frappe.get_doc("Patient Encounter", draft.encounter)
			latest = history.fetch_history(fresh_doc, settings)
			latest_catalog = history.medication_catalog(latest, settings)
			changed = digest != context_hash(latest, latest_catalog)
			frappe.db.rollback()
			doc = frappe.get_doc("Patient Encounter", draft.encounter, for_update=True)
			draft = frappe.get_doc(DRAFT, draft_name, for_update=True)
			if draft.status != "Generating":
				return
			if changed or fingerprint(encounter_snapshot(doc)) != draft.input_hash:
				draft.status = "Stale"
				_persist(draft)
				frappe.db.commit()
				return
			settings = get_settings()
			_current(draft, settings, doc)
			doc.check_permission("write")
			stage = "save_draft"
			draft.context_json = json.dumps(context, default=str)
			draft.summary, draft.instruction = proposal["summary"], proposal["instruction"]
			warnings = (
				proposal["warnings"]
				+ proposal["missing_information"]
				+ investigations.warnings(context)
				+ reports.warnings(context)
			)
			if context["truncated"]:
				warnings.append(
					"History was limited by the configured history window or encounter/investigation count; review completeness."
				)
			if any(record["docstatus"] == 0 for record in context["previous"]):
				warnings.append(
					"History includes unsubmitted encounters. Confirm which prescriptions were authorized."
				)
			draft.warnings = "\n".join(warnings)
			draft.set("items", [])
			for row in proposal["items"]:
				draft.append("items", {**row, "source_ids": json.dumps(row["source_ids"])})
			draft.status = "Needs Review" if warnings or proposal["outcome"] != "draft" else "Ready"
			# No prescription is written here. The status transition uses normal encounter validation.
			if proposal["outcome"] == "draft":
				with service_write():
					doc.sr_encounter_status = settings.review_status
					doc.save()
				draft.expected_status = settings.review_status
			_persist(draft)
			frappe.db.commit()
	except Exception as exc:
		frappe.db.rollback()
		draft = frappe.get_doc(DRAFT, draft_name, for_update=True)
		if draft.status in ("Queued", "Generating"):
			draft.status = "Failed"
			if configuration is not None:
				draft.configuration_json = configuration
			failed_context = audit_storage.read_json(draft, "context_json")
			failed_context["failure"] = {
				"stage": stage,
				"encounter": draft.encounter,
				"error_type": type(exc).__name__,
				**getattr(exc, "report_failure", {}),
				**getattr(exc, "catalog_failure", {}),
			}
			if hasattr(exc, "issues"):
				failed_context["failure"]["issues"] = exc.issues
				failed_context.setdefault("proposal_validation", {})["issues"] = exc.issues
			draft.context_json = json.dumps(failed_context, default=str)
			draft.failure_reason = (
				str(exc)
				if isinstance(exc, DraftError)
				else (
					"Generation failed due to an application or permission error. Check configuration and access, then retry."
				)
			)
			draft.failure_reason = f"[{stage}; encounter={draft.encounter}] {draft.failure_reason}"
			_persist(draft)
			frappe.db.commit()
	finally:
		frappe.set_user(previous_user)


def proposal_from_draft(draft):
	original = audit_storage.read_json(draft, "original_response")
	# A rejected supply proposal keeps its raw response for audit but cannot be approved.
	validation = audit_storage.read_json(draft, "context_json").get("proposal_validation", {})
	try:
		items = [
			{
				key: row.get(key) or ""
				for key in (
					"medication_class",
					"medication",
					"drug_code",
					"dosage",
					"period",
					"dosage_form",
					"dispensing_uom",
					"instruction",
					"rationale",
				)
			}
			| {
				"source_ids": json.loads(row.source_ids or "[]"),
			}
			for row in draft.items
		]
	except (TypeError, ValueError):
		raise DraftError("Source IDs must be a JSON array of source identifiers.") from None
	return {
		"outcome": validation.get("outcome", original.get("outcome")),
		"summary": draft.summary or "",
		"instruction": draft.instruction or "",
		"warnings": validation.get("proposal", {}).get("warnings", original.get("warnings", [])),
		"missing_information": validation.get("missing_information", original.get("missing_information", [])),
		"items": items,
	}


def _review_document(name, modified=None):
	check_reviewer()
	draft = frappe.get_doc(DRAFT, name)
	draft.check_permission("write")
	if modified and str(draft.modified) != str(modified):
		frappe.throw("The draft changed. Reload it before continuing.", frappe.TimestampMismatchError)
	return draft


@frappe.whitelist(methods=["POST"])
def approve_draft(name, modified):
	draft = _review_document(name, modified)
	if draft.status not in ("Ready", "Needs Review"):
		raise DraftError("Only a current reviewable draft can be approved.")
	practitioner = frappe.db.get_value("Healthcare Practitioner", {"user_id": frappe.session.user}, "name")
	if not practitioner:
		frappe.throw(
			"The approving user must be linked to a Healthcare Practitioner.", frappe.PermissionError
		)
	if draft.warnings and (not draft.concerns_resolved or not (draft.review_notes or "").strip()):
		raise DraftError(
			"Document how the listed concerns were resolved and mark them reviewed before approval."
		)
	settings = get_settings()
	doc = frappe.get_doc("Patient Encounter", draft.encounter)
	doc.check_permission("write")
	_current(draft, settings, doc)
	context = history.fetch_history(doc, settings)
	catalog = history.medication_catalog(context, settings)
	changed = draft.context_hash != context_hash(context, catalog)
	# No writes occurred yet. End the read snapshot before obtaining locks in encounter -> draft order.
	frappe.db.rollback()
	doc = frappe.get_doc("Patient Encounter", draft.encounter, for_update=True)
	draft = frappe.get_doc(DRAFT, name, for_update=True)
	if str(draft.modified) != str(modified) or draft.status not in ("Ready", "Needs Review"):
		frappe.throw("The draft changed. Reload it before continuing.", frappe.TimestampMismatchError)
	for source in sorted(context.get("attached_reports", []), key=lambda source: source["id"]):
		try:
			frappe.get_doc("File", source["file_id"], for_update=True)
		except frappe.DoesNotExistError:
			changed = True
	if settings.history_source == "Local read-only API":
		# Lock all local source parents and patient history before the final comparison and write.
		frappe.get_doc("Patient", doc.patient, for_update=True)
		for source in sorted(context["previous"], key=lambda source: source["id"]):
			frappe.get_doc("Patient Encounter", source["id"], for_update=True)
		for source in sorted(context.get("investigations", []), key=lambda source: source["id"]):
			try:
				frappe.get_doc(source["doctype"], source["name"], for_update=True)
			except frappe.DoesNotExistError:
				# The following history comparison detects deletion and marks the draft stale.
				pass
		context = history.fetch_history(doc, settings)
		catalog = history.medication_catalog(context, settings)
		changed = draft.context_hash != context_hash(context, catalog)
	if settings.history_source != "Local read-only API" and "attached_reports" in context:
		changed = (
			changed
			or reports.manifest(doc, context, local_history=False, settings=settings)
			!= context["attached_reports"]
		)
	if changed or fingerprint(encounter_snapshot(doc)) != draft.input_hash:
		draft.status = "Stale"
		_persist(draft)
		return {"status": "Stale", "message": "Clinical records changed. Regenerate the draft."}
	settings = get_settings()
	_current(draft, settings, doc)
	doc.check_permission("write")
	proposal = proposal_from_draft(draft)
	if proposal["outcome"] != "draft":
		raise DraftError(
			"The AI could not support a draft. Regenerate with complete notes or prescribe manually."
		)
	prescriptions.validate_complete(
		proposal, catalog, history.source_ids(context), settings.max_medications, context
	)
	for category, table in TABLES.items():
		rows = [row for row in proposal["items"] if row["medication_class"] == category]
		if rows and not doc.meta.has_field(table):
			raise DraftError("A required medication table is not installed on this encounter.")
		if doc.meta.has_field(table):
			doc.set(table, [])
		for row in rows:
			medicine = next(m for m in catalog["medications"] if m["medication"] == row["medication"])
			values = {key: row[key] for key in ("medication", "drug_code", "dosage", "period", "dosage_form")}
			values.update(strength=medicine["strength"], strength_uom=medicine["strength_uom"])
			child_meta = frappe.get_meta(doc.meta.get_field(table).options)
			for field in ("auto_pex_dispensing_uom", "comment"):
				if not child_meta.has_field(field):
					raise DraftError(
						"Prescription unit/instruction fields are missing. Run the Auto Pex migration."
					)
			values["auto_pex_dispensing_uom"] = row.get("dispensing_uom") or ""
			# sr_drug_instruction is a Link, so free text belongs in the standard comment field.
			values["comment"] = row["instruction"]
			doc.append(table, values)
	with service_write():
		if doc.meta.has_field("sr_medication_template"):
			doc.sr_medication_template = None
		doc.sr_pe_instruction = draft.instruction
		doc.sr_encounter_status = settings.approved_status
		doc.save()
		draft.status = "Approved"
		draft.reviewed_by = frappe.session.user
		draft.reviewed_practitioner = practitioner
		draft.reviewed_at = now_datetime()
		draft.save(ignore_permissions=True)
	return {"status": "Approved", "encounter": doc.name}


@frappe.whitelist(methods=["POST"])
def reject_draft(name, modified):
	draft = _review_document(name, modified)
	# Keep the same lock order as generation and approval.
	doc = frappe.get_doc("Patient Encounter", draft.encounter, for_update=True)
	doc.check_permission("write")
	draft = frappe.get_doc(DRAFT, name, for_update=True)
	if str(draft.modified) != str(modified) or draft.status not in ("Ready", "Needs Review"):
		raise DraftError("This draft has changed or cannot be rejected in its current state.")
	if not (draft.review_notes or "").strip():
		raise DraftError("Enter the reason for rejecting the draft in Clinician Review Notes.")
	draft.status, draft.reviewed_by, draft.reviewed_at = "Rejected", frappe.session.user, now_datetime()
	_persist(draft)
	return {"status": "Rejected"}


def expire_jobs():
	"""Recover interrupted workers and abandoned queued jobs without automatic repeat billing."""
	cutoff = add_to_date(now_datetime(), hours=-1)
	for name in frappe.get_all(
		DRAFT, filters={"status": ["in", ["Queued", "Generating"]], "modified": ["<", cutoff]}, pluck="name"
	):
		draft = frappe.get_doc(DRAFT, name, for_update=True)
		if draft.status in ("Queued", "Generating") and draft.modified < cutoff:
			draft.status = "Failed"
			draft.failure_reason = "The background job was interrupted or did not start. Regenerate to retry."
			_persist(draft)


def _audit_source_allowed(doctype, name, user, required=True, ptype="read", cache=None):
	cache = cache if cache is not None else {}
	key = (doctype, name, required, ptype)
	if key not in cache:
		try:
			if not required and not frappe.db.exists(doctype, name):
				cache[key] = True  # Remote history IDs are not necessarily local records.
			else:
				cache[key] = bool(frappe.has_permission(doctype, ptype, doc=name, user=user))
		except frappe.DoesNotExistError:
			cache[key] = False
	return cache[key]


def draft_permission(doc, user=None, ptype=None, *, sources=None, permission_cache=None):
	user = user or frappe.session.user
	if not doc.encounter:
		return False
	required = "write" if ptype in ("write", "create", "delete") else "read"
	cache = permission_cache if permission_cache is not None else {}
	if not _audit_source_allowed("Patient Encounter", doc.encounter, user, ptype=required, cache=cache):
		return False
	if not _audit_source_allowed("Patient", doc.patient, user, cache=cache):
		return False
	if required == "write" and ROLE not in frappe.get_roles(user):
		return False
	if doc.get("audit_storage_version") == 1:
		if sources is None:
			sources = frappe.get_all(
				audit_storage.SOURCE,
				filters={"draft": doc.name},
				fields=["source_doctype", "source_name", "require_exists"],
				limit_page_length=0,
			)
		dependencies = [(row.source_doctype, row.source_name, row.require_exists) for row in sources]
	else:
		# Legacy fallback is used only until the bounded storage migration has run.
		value = doc.get("context_json")
		if value is None and doc.get("name"):
			value = frappe.db.get_value(DRAFT, doc.name, "context_json")
		try:
			dependencies = audit_storage.context_sources(json.loads(value or "{}"))
		except (ValueError, KeyError, TypeError, DraftError):
			return False
	for doctype, name, must_exist in dependencies:
		if not _audit_source_allowed(doctype, name, user, required=bool(must_exist), cache=cache):
			return False
	return None


def draft_query(user=None):
	# The Frappe permission query still checks every candidate, but it never loads
	# large snapshots. Source references are batched; shared permission checks are
	# reused only within this invocation, so revocations are observed next request.
	user = user or frappe.session.user
	names = frappe.get_list("Patient Encounter", pluck="name", limit_page_length=0, user=user)
	visible, cache = [], {}
	for offset in range(0, len(names), 500):
		candidates = frappe.get_all(
			DRAFT,
			filters={"encounter": ["in", names[offset : offset + 500]]},
			fields=["name", "encounter", "patient", "audit_storage_version"],
			limit_page_length=0,
		)
		for start in range(0, len(candidates), 500):
			batch = candidates[start : start + 500]
			indexed = [row.name for row in batch if row.audit_storage_version == 1]
			by_draft = {name: [] for name in indexed}
			if indexed:
				for row in frappe.get_all(
					audit_storage.SOURCE,
					filters={"draft": ["in", indexed]},
					fields=["draft", "source_doctype", "source_name", "require_exists"],
					limit_page_length=0,
				):
					by_draft[row.draft].append(row)
			visible.extend(
				row.name
				for row in batch
				if draft_permission(
					row, user=user, ptype="read", sources=by_draft.get(row.name), permission_cache=cache
				)
				is not False
			)
	if not visible:
		return "1=0"
	return "`tabAuto Pex AI Draft`.`name` in (" + ",".join(frappe.db.escape(n) for n in visible) + ")"
