"""Keep review prose consistent with validated rows without changing clinical directions."""

import re

from auto_pex.ai.form_policy import catalog_policy
from auto_pex.ai.schema import proposal_issue

DOSE = re.compile(r"\b(\d+(?:\.\d+)?)\s*(drops?|tablets?|capsules?|teaspoons?|ml)\b", re.I)
UNIVERSAL = re.compile(
	r"\b(?:all|every|each)\s+(?:the\s+)?(?:medicines?|medications?|remedies|drugs?|items?)\b", re.I
)
DISPENSING = re.compile(r"\bdispensing\s+quantit(?:y|ies)\b|\bquantity\s+and\s+unit\b", re.I)
MISSING = re.compile(
	r"\b(?:missing|unclear|unresolved|must\s+be\s+confirmed|need\w*\s+to\s+be\s+(?:confirmed|addressed)|confirm\s+all)\b",
	re.I,
)


def sentences(text):
	return re.split(r"(?<=[.!?])\s+|\n+", text)


def conflicting_dose(text, rows):
	if not UNIVERSAL.search(text):
		return False
	claims = {(float(n), unit.lower().rstrip("s")) for n, unit in DOSE.findall(text)}
	if not claims:
		return False
	return any(
		claims
		!= {
			(float(n), unit.lower().rstrip("s"))
			for n, unit in DOSE.findall(str(row.get("instruction") or ""))
		}
		for row in rows
	)


def no_missing_dispensing(rows, catalog):
	if catalog_policy(catalog)["dispensing_optional"]:
		return True
	for row in rows:
		medicine = next(
			(m for m in catalog.get("medications", []) if m.get("medication") == row.get("medication")), {}
		)
		if row.get("dispensing_uom") not in medicine.get("drug_code_uoms", {}).get(row.get("drug_code"), []):
			return False
	return True


def text_problem(text, rows, catalog):
	if conflicting_dose(text, rows):
		return "global administration directions conflict with the medicine-specific rows"
	if DISPENSING.search(text) and MISSING.search(text):
		if not re.search(r"\bunits?\b", text, re.I) or no_missing_dispensing(rows, catalog):
			return "dispensing quantity is not part of Auto Pex; supplied quantity is recorded at invoicing"
	return None


def reconcile_review_text(proposal, catalog):
	"""Only remove demonstrably conflicting sentences; retain raw output in the draft audit."""
	rows = proposal.get("items")
	if (
		proposal.get("outcome") != "draft"
		or not isinstance(rows, list)
		or not rows
		or not all(isinstance(r, dict) for r in rows)
	):
		return []
	changes = []
	for field in ("summary", "instruction", "warnings", "missing_information"):
		value = proposal.get(field)
		texts = [value] if isinstance(value, str) else value
		if not isinstance(texts, list) or not all(isinstance(t, str) for t in texts):
			continue
		cleaned = []
		for text in texts:
			parts = []
			for sentence in sentences(text):
				if MISSING.search(sentence) and not no_missing_dispensing(rows, catalog):
					unit_only = re.sub(r"\bquantity\s+and\s+unit\b", "Dispensing Unit", sentence, flags=re.I)
					if unit_only != sentence:
						changes.append(
							{
								"field": field,
								"source": "review text reconciled with medicine rows",
								"reason": "only Dispensing Unit requires confirmation",
							}
						)
						sentence = re.sub(r"\bUnit are\b", "Unit is", unit_only)
				problem = text_problem(sentence, rows, catalog)
				if problem:
					changes.append(
						{
							"field": field,
							"source": "review text reconciled with medicine rows",
							"reason": problem,
						}
					)
					if conflicting_dose(sentence, rows):
						parts.append("Follow each medicine's individual Instruction; doses may differ.")
				else:
					parts.append(sentence)
			result = " ".join(parts).strip()
			if result:
				cleaned.append(result)
		if changes and cleaned != texts:
			proposal[field] = " ".join(cleaned) if isinstance(value, str) else cleaned
	return changes


def review_text_issues(proposal, catalog):
	rows = proposal.get("items")
	if (
		proposal.get("outcome") != "draft"
		or not isinstance(rows, list)
		or not rows
		or not all(isinstance(r, dict) for r in rows)
	):
		return []
	issues = []
	for field in ("summary", "instruction", "warnings", "missing_information"):
		value = proposal.get(field)
		texts = [value] if isinstance(value, str) else value
		if not isinstance(texts, list):
			continue
		for text in texts:
			if isinstance(text, str):
				for sentence in sentences(text):
					if problem := text_problem(sentence, rows, catalog):
						issues.append(proposal_issue(None, field, problem))
	return issues
