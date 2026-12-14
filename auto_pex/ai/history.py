"""Read-only clinical context API and strict remote adapter."""

import json

import frappe
from frappe.utils import add_days, getdate

from auto_pex.ai import investigations
from auto_pex.ai.operational_policy import allowed_uoms, limit
from auto_pex.ai.pasted_catalog import (
	additional_ids,
	validate_mapping,
	validate_settings_content,
)
from auto_pex.ai.provider import request_json, validate_url
from auto_pex.ai.schema import (
	NOTE_FIELDS,
	RX_FIELDS,
	TABLES,
	DraftError,
	ProposalValidationError,
	proposal_issue,
)

PATIENT_FIELDS = ("sex", "allergies", "medication", "medical_history", "surgical_history")


def _linked_item_uoms(row, settings=None):
	"""Return enabled stock/conversion UOMs for one Medication Linked Item row."""
	permitted = {unit.casefold(): unit for unit in allowed_uoms(settings)}
	code = row.get("item")
	if not code or frappe.db.get_value("Item", code, "disabled") == 1:
		return None
	stock_uom = row.get("stock_uom") or frappe.db.get_value("Item", code, "stock_uom")
	if not isinstance(stock_uom, str) or stock_uom.casefold() not in permitted:
		return None
	units = {permitted[stock_uom.casefold()]}
	for conversion in frappe.get_all(
		"UOM Conversion Detail",
		filters={"parenttype": "Item", "parent": code},
		fields=["uom", "conversion_factor"],
		limit_page_length=501,
	):
		unit = str(conversion.get("uom") or "").casefold()
		if unit in permitted and (conversion.get("conversion_factor") or 0) > 0:
			units.add(permitted[unit])
	return sorted(units)


def _clinical_source(doc):
	doc.apply_fieldlevel_read_permissions()
	return {
		"id": doc.name,
		"kind": "encounter",
		"date": str(doc.encounter_date),
		"modified": str(doc.modified),
		"docstatus": doc.docstatus,
		"status": doc.get("sr_encounter_status") or "",
		"encounter_type": doc.get("sr_encounter_type") or "",
		"created_at": str(doc.creation) if doc.get("creation") else "",
		"notes": {key: doc.get(key) or "" for key in NOTE_FIELDS},
		"instruction": doc.get("sr_pe_instruction") or "",
		"prescriptions": [
			{"medication_class": category, **{key: row.get(key) for key in RX_FIELDS}}
			for category, table in TABLES.items()
			for row in doc.get(table) or []
		],
	}


@frappe.whitelist(methods=["GET"])
def get_history(encounter, history_days=365, history_limit=20):
	"""Patient identity is derived from the authorized encounter, never a caller-supplied patient."""
	doc = frappe.get_doc("Patient Encounter", encounter)
	doc.check_permission("read")
	patient = frappe.get_doc("Patient", doc.patient)
	patient.check_permission("read")
	patient.apply_fieldlevel_read_permissions()
	days, limit = int(history_days), int(history_limit)
	if not 1 <= days <= 3650 or not 1 <= limit <= 100:
		frappe.throw("History limits are outside the supported range.")
	names = frappe.get_list(
		"Patient Encounter",
		filters={
			"patient": doc.patient,
			"name": ["!=", doc.name],
			"docstatus": ["!=", 2],
			"encounter_date": ["between", [add_days(doc.encounter_date, -days), doc.encounter_date]],
			"creation": ["<", doc.creation],
		},
		fields=["name", "encounter_date", "creation"],
		order_by="encounter_date desc, creation desc",
		limit_page_length=limit + 1,
	)
	# A later same-day Followup can qualify the current order. Keep it distinct from
	# historical prescriptions and include it in the same permission-checked window.
	later_followups = frappe.get_list(
		"Patient Encounter",
		filters={
			"patient": doc.patient,
			"name": ["!=", doc.name],
			"docstatus": ["!=", 2],
			"encounter_date": doc.encounter_date,
			"creation": [">=", doc.creation],
			"sr_encounter_type": "Followup",
		},
		fields=["name", "encounter_date", "creation"],
		order_by="creation desc",
		limit_page_length=limit + 1,
	)
	names = sorted(
		{entry.name: entry for entry in [*names, *later_followups]}.values(),
		key=lambda entry: (str(entry.encounter_date), str(entry.creation), entry.name),
		reverse=True,
	)
	records = []
	for entry in names[:limit]:
		previous = frappe.get_doc("Patient Encounter", entry.name)
		previous.check_permission("read")
		records.append(_clinical_source(previous))
	age = None
	if patient.get("dob"):
		age = round((getdate(doc.encounter_date) - getdate(patient.dob)).days / 365.25, 2)
	lab_sources, lab_truncated = investigations.fetch(doc, days, limit)
	return {
		"patient_id": doc.patient,
		"encounter_id": doc.name,
		"patient_history": {
			"id": "patient-history",
			"modified": str(patient.modified),
			"age_years": age,
			**{key: patient.get(key) or "" for key in PATIENT_FIELDS},
		},
		"current": _clinical_source(doc),
		"previous": records,
		"investigations": lab_sources,
		"investigations_truncated": lab_truncated,
		"truncated": len(names) > limit or lab_truncated,
	}


def normalize_history(data, encounter, history_days=None, history_limit=None):
	"""Whitelist clinical keys so arbitrary API fields are never forwarded to OpenAI."""
	try:
		if data["patient_id"] != encounter.patient or data["encounter_id"] != encounter.name:
			raise DraftError("The history API returned a different patient or encounter.")
		previous, current, patient = data["previous"], data["current"], data["patient_history"]
		if not isinstance(previous, list) or len(previous) > 100 or not isinstance(patient, dict):
			raise ValueError
		normalized = []
		ids = set()
		for source in [current, *previous]:
			if not isinstance(source, dict) or not source["id"] or source["id"] in ids:
				raise ValueError
			ids.add(source["id"])
			if source["docstatus"] == 2:
				raise DraftError("Cancelled clinical records cannot be used as prescription sources.")
			if source["docstatus"] not in (0, 1) or not source["modified"]:
				raise ValueError
			if getdate(source["date"]) > getdate(encounter.encounter_date):
				raise DraftError("The history API returned a future clinical record.")
			notes = {key: source["notes"].get(key) or "" for key in NOTE_FIELDS}
			if any(not isinstance(value, str) for value in notes.values()):
				raise ValueError
			rows = source["prescriptions"]
			if not isinstance(rows, list) or len(rows) > 100:
				raise ValueError
			rx = []
			for row in rows:
				if row["medication_class"] not in TABLES:
					raise ValueError
				rx.append(
					{"medication_class": row["medication_class"], **{key: row.get(key) for key in RX_FIELDS}}
				)
			normalized.append(
				{
					"id": str(source["id"]),
					"date": str(source["date"]),
					"modified": str(source["modified"]),
					"docstatus": source["docstatus"],
					"status": str(source.get("status") or ""),
					"encounter_type": str(source.get("encounter_type") or ""),
					"created_at": str(source.get("created_at") or ""),
					"notes": notes,
					"prescriptions": rx,
					"instruction": str(source.get("instruction") or ""),
				}
			)
		if current["id"] != encounter.name or "patient-history" in ids:
			raise ValueError
		ids.add("patient-history")
		if "investigations" not in data:
			raise DraftError(
				"The history API must return investigations (an empty array if none). Update the remote history adapter."
			)
		lab_sources, lab_truncated = investigations.normalize(
			data["investigations"], encounter, history_days, history_limit, ids
		)
		if not patient.get("modified"):
			raise ValueError
		previous_records = sorted(normalized[1:], key=lambda s: (s["date"], s["id"]), reverse=True)
		lab_truncated = lab_truncated or bool(data.get("investigations_truncated"))
		truncated = bool(data.get("truncated")) or lab_truncated
		if history_days is not None:
			cutoff = getdate(add_days(encounter.encounter_date, -int(history_days)))
			within_window = [source for source in previous_records if getdate(source["date"]) >= cutoff]
			truncated = truncated or len(within_window) != len(previous_records)
			previous_records = within_window
		if history_limit is not None:
			truncated = truncated or len(previous_records) > int(history_limit)
			previous_records = previous_records[: int(history_limit)]
		result = {
			"patient_history": {
				"id": "patient-history",
				"modified": str(patient["modified"]),
				"age_years": patient.get("age_years"),
				**{key: str(patient.get(key) or "") for key in PATIENT_FIELDS},
			},
			"current": normalized[0],
			"previous": list(reversed(previous_records)),
			"investigations": lab_sources,
			"investigations_truncated": lab_truncated,
			"truncated": truncated,
			"history_scope": {
				"days": history_days,
				"encounter_limit": history_limit,
				"investigation_limit": history_limit,
			},
		}
		if not any(result["current"]["notes"].values()):
			raise DraftError("Current clinical notes are required before AI generation.")
		if not any(record["prescriptions"] for record in result["previous"]):
			raise DraftError("No previous prescription was found in the available history.")
		if len(json.dumps(result, default=str)) > 150_000:
			raise DraftError("Clinical history is too large. Reduce the configured history range.")
		return result
	except (KeyError, TypeError, ValueError, AttributeError):
		raise DraftError(
			"The history API response does not match the documented clinical context contract."
		) from None


def fetch_history(encounter, settings, *, persist_context=None):
	if settings.history_source == "Remote read-only API":
		validate_url(settings.history_url)
		authorization = settings.get_password("history_authorization", raise_exception=False)
		if not authorization:
			raise DraftError("Configure a read-only history API credential.")
		data = request_json(
			"GET",
			settings.history_url,
			headers={"Authorization": authorization},
			timeout=settings.request_timeout,
			retries=settings.retry_limit,
			params={
				"encounter": encounter.name,
				"history_days": settings.history_days,
				"history_limit": settings.history_limit,
			},
		)
		if isinstance(data, dict) and "message" in data:
			data = data["message"]
	else:
		# The same permission-checked GET handler, without a loopback HTTP request or extra credentials.
		data = get_history(encounter.name, settings.history_days, settings.history_limit)
	context = normalize_history(data, encounter, settings.history_days, settings.history_limit)
	from auto_pex.ai import reports

	context["investigation_source"] = settings.history_source
	local = settings.history_source == "Local read-only API"
	context["report_scope"] = "current-and-history" if local else "current-local-only"
	if persist_context:
		persist_context(context)
	try:
		context["attached_reports"] = reports.manifest(
			encounter, context, local_history=local, settings=settings
		)
	except Exception:
		# Retain payment exclusions even if a later clinical file cannot be read.
		if persist_context:
			persist_context(context)
		raise
	if persist_context:
		persist_context(context)
	return context


def source_ids(context):
	return {
		"patient-history",
		context["current"]["id"],
		*(row["id"] for row in context["previous"]),
		*(row["id"] for row in context.get("investigations", [])),
		*(row["id"] for row in context.get("attached_reports", [])),
	}


def medication_catalog(context, settings):
	from auto_pex.ai.potency import is_historical_source
	from auto_pex.ai.settings_policy import effective_rules, potency_policy, prescription_policy

	pasted = validate_settings_content(settings)
	mapped = {row["medication_id"]: row for row in pasted}
	allowed_names = additional_ids(settings) | set(mapped)
	rules = effective_rules(settings)
	repeat_policy = potency_policy(settings)
	historical_potencies = {
		row["medication"]
		for source in context["previous"]
		for row in source["prescriptions"]
		if is_historical_source(row, repeat_policy)
	}
	names = {
		row["medication"]
		for source in context["previous"]
		for row in source["prescriptions"]
		if row.get("medication")
	}
	names.update(additional_ids(settings))
	names.update(mapped)
	# Exclude withdrawn candidates before loading masters/Items or enforcing the size limit.
	# A blocked historical medicine is evidence, not a currently permitted candidate.
	names = {
		name
		for name in names
		if not rules.get(name, {}).get("blocked")
		and not (name in historical_potencies and name not in allowed_names)
	}
	maximum = limit(settings, "max_catalog_medications")
	if len(names) > maximum:
		raise DraftError(f"The medication catalog exceeds {maximum} medications.")
	identifiers = {name.casefold(): name for name in names}
	for row in pasted:
		code = row.get("code", "").casefold()
		if code in identifiers and identifiers[code] != row["medication_id"]:
			raise DraftError("A pasted code conflicts with another permitted ERP Medication ID.")
	medications = []
	unusable = []
	for name in sorted(names):
		try:
			doc = validate_mapping(mapped[name]) if name in mapped else frappe.get_doc("Medication", name)
		except frappe.DoesNotExistError:
			raise DraftError(
				"A permitted medication does not exist. Check exact ERP Medication IDs."
			) from None
		if name not in mapped:
			doc.check_permission("read")
		if doc.get("disabled") or doc.get("medication_class") not in TABLES:
			continue
		item_uoms = {}
		for linked_item in doc.get("linked_items") or []:
			units = _linked_item_uoms(linked_item, settings)
			if units:
				item_uoms[linked_item.item] = units
		if not item_uoms:
			unusable.append(name)
			continue
		medications.append(
			{
				"medication": name,
				"generic_name": doc.get("generic_name"),
				"pasted_knowledge": mapped.get(name),
				"medication_class": doc.medication_class,
				"strength": doc.get("strength"),
				"strength_uom": doc.get("strength_uom"),
				"dosage_form": doc.get("dosage_form"),
				"drug_codes": sorted(item_uoms),
				"drug_code_uoms": item_uoms,
			}
		)
	if unusable:
		error = DraftError(
			"Every permitted Medication must have an active linked Item with a permitted stock UOM "
			+ " or ".join(allowed_uoms(settings))
			+ " before AI generation."
		)
		error.catalog_failure = {"unusable_medications": unusable}
		raise error
	if not medications:
		raise DraftError("No active, supported medications were found for the clinical history.")
	catalog = {
		"medications": medications,
		"rules": rules,
		"allowed_medications": sorted(allowed_names),
		"prescription_policy": prescription_policy(settings),
		"repeat_potency_policy": repeat_policy,
	}
	for key, doctype in (
		("dosages", "Prescription Dosage"),
		("periods", "Prescription Duration"),
		("dosage_forms", "Dosage Form"),
	):
		values = frappe.get_list(doctype, pluck="name", order_by="name", limit_page_length=501)
		if len(values) > 500:
			raise DraftError("A prescription reference catalog exceeds the supported size.")
		catalog[key] = values
	catalog["dispensing_uoms"] = sorted(
		{unit for medicine in medications for units in medicine["drug_code_uoms"].values() for unit in units}
	)
	catalog["dosage_definitions"] = []
	for name in catalog["dosages"]:
		dosage = frappe.get_doc("Prescription Dosage", name)
		dosage.check_permission("read")
		catalog["dosage_definitions"].append(
			{
				"name": name,
				"schedule": [
					{key: row.get(key) for key in ("strength", "strength_time")}
					for row in dosage.get("dosage_strength") or []
				],
			}
		)
	catalog["duration_definitions"] = []
	for name in catalog["periods"]:
		duration = frappe.get_doc("Prescription Duration", name)
		duration.check_permission("read")
		catalog["duration_definitions"].append(
			{"name": name, "number": duration.number, "unit": duration.period}
		)
	return catalog


def validate_catalog(proposal, catalog):
	allowed = {row["medication"]: row for row in catalog["medications"]}
	issues = []
	for index, row in enumerate(proposal["items"], 1):
		if not isinstance(row, dict):
			continue  # Schema validation reports malformed rows.
		medicine = allowed.get(row.get("medication")) if isinstance(row.get("medication"), str) else None
		if not medicine:
			issues.append(proposal_issue(index, "medication", "not in the permitted catalog"))
			continue
		if medicine["medication_class"] != row.get("medication_class"):
			issues.append(proposal_issue(index, "medication_class", "does not match the catalog medication"))
		if row.get("drug_code") not in medicine["drug_codes"]:
			issues.append(
				proposal_issue(
					index,
					"drug_code",
					"does not belong to this medication or is disabled",
					allowed_values=medicine["drug_codes"],
				)
			)
		else:
			permitted_uoms = medicine.get("drug_code_uoms", {}).get(row["drug_code"], [])
			if row.get("dispensing_uom") and row.get("dispensing_uom") not in permitted_uoms:
				issues.append(
					proposal_issue(
						index,
						"dispensing_uom",
						"not permitted for the selected drug code",
						allowed_values=permitted_uoms,
					)
				)
		for field, key in (
			("dosage", "dosages"),
			("period", "periods"),
			("dosage_form", "dosage_forms"),
		):
			if row.get(field) not in catalog.get(key, []):
				issues.append(proposal_issue(index, field, "not in the permitted reference catalog"))
		if medicine["dosage_form"] and row.get("dosage_form") != medicine["dosage_form"]:
			issues.append(proposal_issue(index, "dosage_form", "does not match the catalog medication"))
		mapping = medicine.get("pasted_knowledge") or {}
		if mapping.get("drug_code") and row.get("drug_code") != mapping["drug_code"]:
			issues.append(
				proposal_issue(index, "drug_code", "differs from the explicit pasted catalog mapping")
			)
		rule = catalog.get("rules", {}).get(row["medication"], {})
		if rule.get("blocked"):
			issues.append(
				proposal_issue(index, "medication", "blocked by configured prescribing constraints")
			)
		for field, key in (("dosage", "dosages"), ("period", "periods"), ("drug_code", "drug_codes")):
			if key in rule and row.get(field) not in rule[key]:
				issues.append(proposal_issue(index, field, "violates configured prescribing constraints"))
	if issues:
		raise ProposalValidationError(issues)
