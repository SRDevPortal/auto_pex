"""Prescription evidence and audited preparation using Bharat's form-specific rules."""

import copy

from auto_pex.ai.schema import (
	ProposalValidationError,
	issue_message,
	validate_proposal,
	without_dispensing_quantity,
)

DISPENSING_FIELDS = {"dispensing_uom"}
REVIEW_INSTRUCTION = (
	"Reviewer input required: record the approved dispensing unit in the current "
	"encounter notes or prescribing constraints, then regenerate; otherwise prescribe manually. "
	"No medication rows have been accepted."
)


def resolve_drug_code(row, catalog):
	"""Fill only an absent identifier with a unique currently permitted linked item."""
	medicine = next(
		(
			medicine
			for medicine in catalog.get("medications", [])
			if medicine["medication"] == row.get("medication")
			and medicine["medication_class"] == row.get("medication_class")
		),
		None,
	)
	if not medicine:
		return None
	rule = catalog.get("rules", {}).get(row["medication"], {})
	if rule.get("blocked"):
		return None
	codes = set(medicine["drug_codes"])
	if "drug_codes" in rule:
		codes.intersection_update(rule["drug_codes"])
	mapping = medicine.get("pasted_knowledge") or {}
	if mapping.get("drug_code"):
		codes.intersection_update([mapping["drug_code"]])
	existing = row.get("drug_code")
	if isinstance(existing, str) and existing.strip():
		return existing if existing in codes else None
	if existing is not None and not isinstance(existing, str):
		return None
	return next(iter(codes)) if len(codes) == 1 else None


def permitted_dispensing_uoms(medicine, drug_code):
	return set((medicine or {}).get("drug_code_uoms", {}).get(drug_code, []))


def historical_candidates(context, catalog):
	"""Present explicit draft-field aliases alongside untouched historical evidence."""
	result = []
	for source in context.get("previous", []):
		for index, row in enumerate(source["prescriptions"], 1):
			code = resolve_drug_code(row, catalog)
			medicine = next(
				(m for m in catalog.get("medications", []) if m["medication"] == row.get("medication")),
				None,
			)
			unit = row.get("auto_pex_dispensing_uom")
			if not isinstance(unit, str) or unit not in permitted_dispensing_uoms(medicine, code):
				unit = None
			candidate = {
				"source_id": source["id"],
				"historical_row": index,
				**{
					key: row.get(key)
					for key in ("medication_class", "medication", "dosage", "period", "dosage_form")
				},
				"drug_code": code,
				"dispensing_uom": unit,
				"value_sources": {
					"drug_code": (
						"historical drug_code"
						if row.get("drug_code") == code
						else "unique permitted catalog code"
					)
					if code
					else None,
					"dispensing_uom": "historical auto_pex_dispensing_uom" if unit else None,
				},
				"unresolved_fields": [key for key, value in (("drug_code", code),) if value is None],
			}
			result.append(candidate)
	return result


def prepare_proposal(proposal, catalog, context=None):
	"""Keep the provider response intact; audit any unambiguous identifier completion."""
	prepared, adjustments = without_dispensing_quantity(copy.deepcopy(proposal)), []
	if not isinstance(prepared, dict) or not isinstance(prepared.get("items"), list):
		return prepared, adjustments
	for index, row in enumerate(prepared["items"], 1):
		if not isinstance(row, dict):
			continue
		value = row.get("drug_code")
		copied_medication = (
			isinstance(value, str) and value == row.get("medication") and not resolve_drug_code(row, catalog)
		)
		if value is None or (isinstance(value, str) and not value.strip()) or copied_medication:
			code = resolve_drug_code({**row, "drug_code": None} if copied_medication else row, catalog)
			if code:
				row["drug_code"] = code
				adjustments.append(
					{
						"row": index,
						"field": "drug_code",
						"source": "unique permitted catalog code",
						"expected_value": code,
					}
				)
	from auto_pex.ai.form_policy import (
		administration_source,
		current_order,
		directions,
		medicine_form,
		normalized,
		pack_count,
		pack_defaults,
	)

	order = current_order(context or {}, catalog)
	defaults = pack_defaults(catalog)
	targets = {t["medication"]: t["count"] for t in order["targets"]}
	# Preserve the raw provider output separately; record every removed row for review.
	if order["exclusive"] and targets and not order["issues"]:
		kept = []
		for index, row in enumerate(prepared["items"], 1):
			if (
				isinstance(row, dict)
				and isinstance(row.get("medication"), str)
				and row["medication"] not in targets
			):
				adjustments.append(
					{
						"row": index,
						"field": "items",
						"source": "exclusive current order",
						"medication": row["medication"],
					}
				)
			else:
				kept.append(row)
		prepared["items"] = kept
		prepared["summary"] = (
			"Current order only: "
			+ "; ".join(f"{name}: {count} planned pack(s)" for name, count in targets.items())
			+ ". Review the administration directions before approval."
		)
	from auto_pex.ai.potency import repeat_resolution

	resolution = repeat_resolution(context or {}, catalog)
	if not resolution["issues"]:
		for index, row in enumerate(prepared["items"], 1):
			if not isinstance(row, dict):
				continue
			for replacement in resolution["replacements"]:
				if (
					row.get("medication") == replacement["historical_medication"]
					and row.get("medication_class") == replacement["medication_class"]
				):
					row["medication"] = replacement["medication"]
					row["drug_code"] = replacement["drug_code"]
					medicine = next(m for m in catalog["medications"] if m["medication"] == row["medication"])
					units = permitted_dispensing_uoms(medicine, row["drug_code"])
					if row.get("dispensing_uom") and row["dispensing_uom"] not in units and len(units) == 1:
						row["dispensing_uom"] = next(iter(units))
					adjustments.append(
						{
							"row": index,
							"field": "medication",
							"source": "verified allowed repeat medication",
							"source_id": replacement["source_id"],
						}
					)
	for index, row in enumerate(prepared["items"], 1):
		if not isinstance(row, dict):
			continue
		row.setdefault("dispensing_uom", "")
		if isinstance(row.get("medication"), str) and row["medication"] in targets and not order["issues"]:
			source_id, old = administration_source(context or {}, row["medication"])
			refs = row.get("source_ids")
			if (
				old
				and isinstance(refs, list)
				and normalized(row.get("instruction")) == normalized(directions(old))
				and source_id not in refs
			):
				refs.append(source_id)
				adjustments.append(
					{
						"row": index,
						"field": "source_ids",
						"source": "matching latest authorized directions",
						"source_id": source_id,
					}
				)
		form = medicine_form(row, catalog)
		if form in defaults and not order["issues"]:
			count = targets.get(row.get("medication"), defaults[form])
			if pack_count(row.get("dosage")) == count and row.get("dosage") in catalog.get("dosages", []):
				continue  # Preserve the clinician's existing, equivalent ERP label.
			dosage = next(
				(d for d in (f"{count} UNIT", f"{count} UNITS") if d in catalog.get("dosages", [])), None
			)
			if dosage and row.get("dosage") != dosage:
				row["dosage"] = dosage
				adjustments.append(
					{
						"row": index,
						"field": "dosage",
						"source": "current pack order or form default",
						"expected_value": dosage,
					}
				)
	from auto_pex.ai.review_text import reconcile_review_text

	adjustments.extend(reconcile_review_text(prepared, catalog))
	return prepared, adjustments


def collect_issues(proposal, catalog, source_ids, max_items, context=None):
	"""Run every applicable check; malformed fields must not hide other discrepancies."""
	from auto_pex.ai.dosage import dosage_issues
	from auto_pex.ai.form_policy import form_issues
	from auto_pex.ai.history import validate_catalog
	from auto_pex.ai.repeat import evidence_issues, pack_issues
	from auto_pex.ai.review_text import review_text_issues

	issues = []
	if context is not None and isinstance(proposal, dict):
		issues.extend(evidence_issues(proposal, context, source_ids, catalog))
	try:
		validate_proposal(proposal, source_ids, max_items)
	except ProposalValidationError as exc:
		issues.extend(exc.issues)
	if isinstance(proposal, dict) and isinstance(proposal.get("items"), list):
		try:
			validate_catalog(proposal, catalog)
		except ProposalValidationError as exc:
			issues.extend(exc.issues)
		if context is not None:
			issues.extend(pack_issues(proposal, catalog, context))
		issues.extend(dosage_issues(proposal, catalog))
		issues.extend(form_issues(proposal, catalog, context))
		issues.extend(review_text_issues(proposal, catalog))
	return [issue for index, issue in enumerate(issues) if issue not in issues[:index]]


def validate_complete(proposal, catalog, source_ids, max_items, context):
	issues = collect_issues(proposal, catalog, source_ids, max_items, context)
	if issues:
		raise ProposalValidationError(issues)


def validate_for_review(proposal, catalog, source_ids, max_items, context=None):
	"""Unresolved supply goes to review without accepting a partial prescription."""
	proposal = without_dispensing_quantity(proposal)
	issues = collect_issues(proposal, catalog, source_ids, max_items, context)
	if any(issue["field"] in ("potency", "repeat_baseline") for issue in issues):
		return {
			"outcome": "unable_to_draft",
			"summary": "Select the intended submitted prescription before regeneration."
			if any(issue["field"] == "repeat_baseline" for issue in issues)
			else "Medicine identity or requested potency needs clinician review.",
			"instruction": "",
			"warnings": proposal.get("warnings", []),
			"missing_information": [issue_message(issue) for issue in issues],
			"items": [],
		}, issues
	if any(not issue.get("row") or issue["field"] not in DISPENSING_FIELDS for issue in issues):
		raise ProposalValidationError(issues)
	if not issues:
		return proposal, []
	return {
		"outcome": "unable_to_draft",
		"summary": "Dispensing Unit needs clinician input before a prescription draft can be generated.",
		"instruction": "",
		"warnings": proposal["warnings"],
		"missing_information": [
			*proposal["missing_information"],
			*(issue_message(issue) for issue in issues),
			REVIEW_INSTRUCTION,
		],
		"items": [],
	}, issues
