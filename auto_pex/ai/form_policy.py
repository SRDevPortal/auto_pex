"""Bharat's planned packs and bounded current-order selection; never invoice quantities."""

import re

from auto_pex.ai.quantity_overrides import instruction_text
from auto_pex.ai.schema import MAX_PACK_COUNT, proposal_issue


def catalog_policy(catalog):
	from auto_pex.ai.settings_policy import default_prescription_policy

	# Newly generated catalogs always carry the saved settings. Only old snapshots fall back.
	return (
		catalog["prescription_policy"] if "prescription_policy" in catalog else default_prescription_policy()
	)


def form_rules(catalog):
	return {r["dosage_form"].strip().casefold(): r for r in catalog_policy(catalog)["form_rules"]}


def pack_defaults(catalog):
	return {
		name: rule["default_packs"]
		for name, rule in form_rules(catalog).items()
		if rule["dosage_meaning"] == "Planned Packs"
	}


PACK_DOSAGE = re.compile(r"([1-9]\d*) UNIT(?:S)?", re.I)
NUMBER_WORDS = {
	word: count
	for count, word in enumerate(
		("one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten"), 1
	)
}
ORDER_COUNT = r"(?P<count>\d+|" + "|".join(NUMBER_WORDS) + r")"
ORDER = re.compile(
	r"^(?:add|send|dispense)\s+(?P<only>only\s+)?" + ORDER_COUNT + r"\s*"
	r"(?:units?|pieces?|pcs?|packs?|bottles?|nos)\s+(?:of\s+)?(?P<target>.+?)\s*[.!]?$",
	re.I,
)
NAMED_ORDER = re.compile(
	r"^(?:add|send|dispense)\s+(?P<only>only\s+)?(?P<target>.+?)\s*(?:[-:=]\s*)?"
	+ ORDER_COUNT
	+ r"\s*(?:units?|pieces?|pcs?|packs?|bottles?|nos)\s*[.!]?$",
	re.I,
)


def medicine_form(row, catalog):
	"""Use the master form, never a proposed form that could bypass a check."""
	medicine = next(
		(m for m in catalog.get("medications", []) if m.get("medication") == row.get("medication")),
		{},
	)
	return str(medicine.get("dosage_form") or "").strip().casefold()


def pack_count(dosage):
	match = PACK_DOSAGE.fullmatch(dosage) if isinstance(dosage, str) else None
	if not match or len(match[1]) > 12:
		return None
	count = int(match[1])
	return count if count <= MAX_PACK_COUNT else None


def directions(row):
	return row.get("comment") or row.get("sr_drug_instruction") or row.get("instruction") or ""


def normalized(value):
	return " ".join(instruction_text(value).split()).casefold()


def administration_source(context, name):
	"""The unique latest submitted directions for this medicine, if available."""
	sources = [
		s
		for s in context.get("previous", [])
		if s.get("docstatus") == 1 and any(r.get("medication") == name for r in s.get("prescriptions", []))
	]
	latest = max((s["date"] for s in sources), default=None)
	sources = [s for s in sources if s["date"] == latest]
	if len(sources) == 1:
		source = sources[0]
		matches = [r for r in source["prescriptions"] if r.get("medication") == name]
		if len(matches) == 1 and directions(matches[0]):
			return source["id"], matches[0]
	return None, None


def _direction_issues(index, row, context):
	"""Pack-only orders do not authorize rewriting the medicine's administration."""
	current = context.get("current", {})
	text = normalized(row.get("instruction"))
	if text and any(
		text in normalized(value)
		for value in (current.get("notes", {}).get("sr_notes"), current.get("instruction"))
	):
		return []
	source_id, old = administration_source(context, row.get("medication"))
	refs = row.get("source_ids")
	if old and text == normalized(directions(old)) and isinstance(refs, list) and source_id in refs:
		return []
	return [
		proposal_issue(
			index,
			"instruction",
			"pack-only order requires the authorized administration directions and their source; do not invent or change them",
		)
	]


def _aliases(medicine):
	names = [medicine["medication"], *medicine.get("drug_codes", [])]
	knowledge = medicine.get("pasted_knowledge") or {}
	names.extend(knowledge.get(key) or "" for key in ("code", "name"))
	# Size is not part of the spoken product name, e.g. Le Cream 30 gm -> Le Cream.
	names += [re.sub(r"\s+\d+(?:\.\d+)?\s*(?:ml|gm|g)\s*$", "", n, flags=re.I) for n in names]
	return {name.strip().casefold() for name in names if name.strip()}


def order_clauses(text):
	"""Keep explicit totals separate from surrounding notes and other counted products."""
	for sentence in re.split(r"[\n;]|(?<!\d)\.(?!\d)", instruction_text(text)):
		parts = re.split(r"\band\b", sentence, flags=re.I)
		if (
			len(parts) > 1
			and re.match(r"^\s*(?:send|add|dispense)\b", parts[0], re.I)
			and all(
				re.search(r"\b\d+\s*(?:units?|pieces?|pcs?|packs?|bottles?|nos)\b", part, re.I)
				for part in parts
			)
		):
			for part in parts:
				yield part if re.match(r"^\s*(?:send|add|dispense)\b", part, re.I) else "Send " + part.strip()
		else:
			yield sentence


def current_order(context, catalog):
	"""Resolve exact named products or a unique form in the latest submitted plan.

	Generic form orders never select a medicine from catalog descriptions or diagnoses.
	Unrecognized exclusive orders fail closed instead of falling back to a full repeat.
	"""
	current = context.get("current", {})
	result = {"exclusive": False, "targets": [], "issues": [], "source_id": current.get("id")}
	rules = form_rules(catalog)
	medicines = [
		m
		for m in catalog.get("medications", [])
		if not catalog.get("rules", {}).get(m["medication"], {}).get("blocked")
	]
	sources = [s for s in context.get("previous", []) if s.get("docstatus") == 1 and s.get("prescriptions")]
	latest_date = max((s["date"] for s in sources), default=None)
	latest = [s for s in sources if s["date"] == latest_date]
	for text in (current.get("notes", {}).get("sr_notes"), current.get("instruction")):
		for clause in order_clauses(text):
			clause = clause.strip()
			if not clause:
				continue
			exclusive = bool(re.match(r"^(?:add|send|dispense)\s+only\b", clause, re.I))
			result["exclusive"] |= exclusive
			match = ORDER.fullmatch(clause) or NAMED_ORDER.fullmatch(clause)
			if re.search(r"(?<!\w)[-+]\d+\s*(?:units?|pieces?|pcs?|packs?|bottles?|nos)\b", clause, re.I):
				match = None  # A sign attached to the count is not a name/count separator.
			if not match:
				pack_request = re.search(r"\b(?:add|send|dispense)\b", clause, re.I) and re.search(
					r"\b(?:units?|pieces?|pcs?|packs?|bottles?|nos)\b", clause, re.I
				)
				if exclusive or pack_request:
					result["issues"].append(
						proposal_issue(
							None,
							"current_order",
							"pack order needs an unambiguous product and positive total pack count",
						)
					)
				continue
			target = match["target"].strip().rstrip("-:= ").casefold()
			candidates = [m for m in medicines if target in _aliases(m)]
			if target in rules:
				form_meds = [m for m in medicines if medicine_form(m, catalog) == target]
				if len(latest) == 1:
					names = {r.get("medication") for r in latest[0]["prescriptions"]}
					candidates = [m for m in form_meds if m["medication"] in names]
				else:
					candidates = []
				if not candidates and not sources:
					candidates = form_meds
			count_text = match["count"].casefold()
			count = (
				NUMBER_WORDS.get(count_text)
				if count_text in NUMBER_WORDS
				else int(count_text)
				if len(count_text) <= 12
				else 0
			)
			if len(candidates) != 1 or not 0 < count <= MAX_PACK_COUNT:
				result["issues"].append(
					proposal_issue(
						None,
						"current_order",
						"pack order does not identify one supported medicine and a positive whole count",
					)
				)
				continue
			medicine = candidates[0]
			entry = {"medication": medicine["medication"], "count": count}
			rule = rules.get(medicine_form(medicine, catalog))
			if rule and not rule["allow_order_override"] and entry["count"] != rule["default_packs"]:
				result["issues"].append(
					proposal_issue(
						None,
						"current_order",
						"current order conflicts with the fixed pack count in Medicine Form Rules",
						expected_value=rule["default_packs"],
					)
				)
			old = next((t for t in result["targets"] if t["medication"] == entry["medication"]), None)
			if old and old["count"] != entry["count"]:
				result["issues"].append(
					proposal_issue(
						None, "current_order", "conflicting current pack counts require clarification"
					)
				)
			elif not old:
				result["targets"].append(entry)
	return result


def form_issues(proposal, catalog, context):
	order = current_order(context or {}, catalog)
	policy = catalog_policy(catalog)
	defaults = pack_defaults(catalog)
	issues = list(order["issues"])
	rows = [r for r in proposal.get("items", []) if isinstance(r, dict)]
	if proposal.get("outcome") != "draft":
		return []
	targets = {t["medication"]: t["count"] for t in order["targets"]}
	actual = {r["medication"] for r in rows if isinstance(r.get("medication"), str)}
	for name in targets.keys() - actual:
		issues.append(proposal_issue(None, "items", "current order medicine is missing", medication=name))
	for index, row in enumerate(proposal.get("items", []), 1):
		if not isinstance(row, dict):
			continue
		name = row.get("medication")
		if not isinstance(name, str):
			continue
		form = medicine_form(row, catalog)
		if not policy["dispensing_optional"]:
			if not isinstance(row.get("dispensing_uom"), str) or not row["dispensing_uom"].strip():
				issues.append(
					proposal_issue(index, "dispensing_uom", "a dispensing unit is required by settings")
				)
		if order["exclusive"] and name not in targets:
			issues.append(
				proposal_issue(
					index, "medication", "not selected by the exclusive current order", medication=name
				)
			)
		refs = row.get("source_ids")
		if name in targets and (not isinstance(refs, list) or order["source_id"] not in refs):
			issues.append(proposal_issue(index, "source_ids", "must cite the current pack order"))
		if name in targets:
			issues.extend(_direction_issues(index, row, context or {}))
		if form in defaults:
			expected = targets.get(name, defaults[form])
			if pack_count(row.get("dosage")) != expected:
				issues.append(
					proposal_issue(
						index,
						"dosage",
						"planned pack count differs from the current order or form default",
						expected_value=f"{expected} UNIT",
					)
				)
			if not isinstance(row.get("instruction"), str) or not row["instruction"].strip():
				issues.append(
					proposal_issue(
						index,
						"instruction",
						"written administration directions are required separately from planned packs",
					)
				)
	return issues
