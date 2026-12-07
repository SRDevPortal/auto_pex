"""Legacy prescription evidence and conservative proposal preparation; no inferred supply defaults."""

import copy
import math

from auto_pex.ai.schema import ProposalValidationError, issue_message, validate_proposal

DISPENSING_FIELDS = {"dispensing_quantity", "dispensing_uom"}
REVIEW_INSTRUCTION = (
	"Reviewer input required: record the approved total dispensing quantity and unit in the current "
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
			quantity = row.get("auto_pex_dispensing_quantity")
			if (
				isinstance(quantity, bool)
				or not isinstance(quantity, int | float)
				or not math.isfinite(quantity)
				or quantity <= 0
			):
				quantity = None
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
				"dispensing_quantity": quantity,
				"dispensing_uom": unit,
				"value_sources": {
					"drug_code": (
						"historical drug_code"
						if row.get("drug_code") == code
						else "unique permitted catalog code"
					)
					if code
					else None,
					"dispensing_quantity": "historical auto_pex_dispensing_quantity" if quantity else None,
					"dispensing_uom": "historical auto_pex_dispensing_uom" if unit else None,
				},
				"unresolved_fields": [
					key
					for key, value in (
						("drug_code", code),
						("dispensing_quantity", quantity),
						("dispensing_uom", unit),
					)
					if value is None
				],
			}
			result.append(candidate)
	return result


def prepare_proposal(proposal, catalog):
	"""Keep the provider response intact; audit any unambiguous identifier completion."""
	prepared, adjustments = copy.deepcopy(proposal), []
	if not isinstance(prepared, dict) or not isinstance(prepared.get("items"), list):
		return prepared, adjustments
	for index, row in enumerate(prepared["items"], 1):
		if not isinstance(row, dict):
			continue
		value = row.get("drug_code")
		if value is None or (isinstance(value, str) and not value.strip()):
			code = resolve_drug_code(row, catalog)
			if code:
				row["drug_code"] = code
				adjustments.append(
					{"row": index, "field": "drug_code", "source": "unique permitted catalog code"}
				)
	return prepared, adjustments


def collect_issues(proposal, catalog, source_ids, max_items, context=None):
	"""Run every applicable check; malformed fields must not hide other discrepancies."""
	from auto_pex.ai.dosage import dosage_issues
	from auto_pex.ai.history import validate_catalog
	from auto_pex.ai.repeat import evidence_issues, pack_issues

	issues = []
	if context is not None and isinstance(proposal, dict):
		issues.extend(evidence_issues(proposal, context, source_ids))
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
	return [issue for index, issue in enumerate(issues) if issue not in issues[:index]]


def validate_complete(proposal, catalog, source_ids, max_items, context):
	issues = collect_issues(proposal, catalog, source_ids, max_items, context)
	if issues:
		raise ProposalValidationError(issues)


def validate_for_review(proposal, catalog, source_ids, max_items, context=None):
	"""Unresolved supply goes to review without accepting a partial prescription."""
	issues = collect_issues(proposal, catalog, source_ids, max_items, context)
	if any(not issue.get("row") or issue["field"] not in DISPENSING_FIELDS for issue in issues):
		raise ProposalValidationError(issues)
	if not issues:
		return proposal, []
	return {
		"outcome": "unable_to_draft",
		"summary": "Dispensing values need clinician input before a prescription draft can be generated.",
		"instruction": "",
		"warnings": proposal["warnings"],
		"missing_information": [
			*proposal["missing_information"],
			*(issue_message(issue) for issue in issues),
			REVIEW_INSTRUCTION,
		],
		"items": [],
	}, issues
