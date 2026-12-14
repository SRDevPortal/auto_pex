"""Resolve the configured repeat potency rule from exact permitted ERP identities.

No fuzzy names, formulation ingredients, Strength values or model-proposed aliases.
Historical prescriptions are never modified.
"""

import re

from auto_pex.ai.form_policy import current_order
from auto_pex.ai.quantity_overrides import instruction_text
from auto_pex.ai.schema import proposal_issue
from auto_pex.ai.settings_policy import potency_policy

IDENTITY = re.compile(
	r"(?P<medicine>[A-Za-z][A-Za-z .'-]*?)\s+(?P<potency>[1-9][0-9]*)"
	r"(?:\s+(?P<size>\d+(?:\.\d+)?)\s*(?P<unit>ML|GM|G))?",
	re.I,
)


def identity(name):
	match = IDENTITY.fullmatch(name.strip()) if isinstance(name, str) else None
	if not match:
		return None
	return {
		"medicine": " ".join(match["medicine"].split()).casefold(),
		"potency": int(match["potency"]),
		"pack": (match["size"] or "", (match["unit"] or "").casefold()),
	}


def is_historical_source(row, policy):
	if row.get("medication_class") != "Homeopathic Medicine":
		return False
	name = str(row.get("medication") or "")
	parsed = identity(name)
	if parsed:
		return parsed["potency"] == policy["source_potency"]
	return bool(re.search(rf"(?<![\w-]){policy['source_potency']}(?!\w)(?!\s*(?:ml|gm|g)\b)", name, re.I))


def _allowed(medicine, catalog):
	name = medicine.get("medication")
	return (
		("allowed_medications" not in catalog or name in catalog["allowed_medications"])
		and not medicine.get("disabled")
		and not catalog.get("rules", {}).get(name, {}).get("blocked")
	)


def _explicit_potency(context, medicine, potency):
	current = context.get("current", {})
	text = "\n".join(
		instruction_text(value)
		for value in (current.get("notes", {}).get("sr_notes"), current.get("instruction"))
	)
	# Do not mistake pack volume, course duration or pack counts for an explicit potency.
	return bool(
		(
			medicine in text.casefold()
			or re.search(rf"\b(?:potency|keep|use|continue|repeat|send)\s+(?:at\s+)?{potency}\b", text, re.I)
		)
		and re.search(
			rf"(?<![\w-]){potency}(?!\w)(?!\s*(?:ml|gm|g|days?|weeks?|units?|pcs|packs?|bottles?)\b)",
			text,
			re.I,
		)
	)


def repeat_resolution(context, catalog):
	from auto_pex.ai.prescriptions import resolve_drug_code
	from auto_pex.ai.repeat import repeat_baseline

	result = {"replacements": [], "issues": [], "source_id": None, "expected_medications": []}
	policy = catalog.get("repeat_potency_policy")
	policy = (
		potency_policy({})
		if policy is None
		else potency_policy({f"repeat_potency_{k}": v for k, v in policy.items()})
	)
	if not policy["enabled"]:
		return result
	source_potency, replacement_potency = policy["source_potency"], policy["replacement_potency"]
	order = current_order(context, catalog)
	if order["exclusive"]:
		return result  # Scope takes priority; never reintroduce a medicine to a syrup-only order.
	baseline = repeat_baseline(context, catalog)
	selected_names = None
	if baseline["mode"] == "other":
		if not any(
			is_historical_source(row, policy)
			for source in context.get("previous", [])
			for row in source.get("prescriptions", [])
		):
			return result
		current = context.get("current", {})
		requests = [
			match[1].strip(" .")
			for text in (current.get("notes", {}).get("sr_notes"), current.get("instruction"))
			for line in instruction_text(text).splitlines()
			if (match := re.fullmatch(r"\s*(?:continue|repeat)\s+(.+?)\s*", line, re.I))
		]
		if not requests:
			return result
		sources = [
			s for s in context.get("previous", []) if s.get("docstatus") == 1 and s.get("prescriptions")
		]
		latest_date = max((s["date"] for s in sources), default=None)
		latest = [s for s in sources if s["date"] == latest_date]
		if len(latest) != 1:
			result["issues"].append(
				proposal_issue(
					None,
					"potency",
					"continuation needs one unambiguous submitted prescription for clinician review",
				)
			)
			return result
		selected_names = set()
		for request in requests:
			matches = [
				row["medication"]
				for row in latest[0]["prescriptions"]
				if is_historical_source(row, policy)
				and (
					request.casefold() == row["medication"].casefold()
					or (
						identity(row["medication"])
						and request.casefold()
						in (
							identity(row["medication"])["medicine"],
							identity(row["medication"])["medicine"] + f" {source_potency}",
						)
					)
				)
			]
			if len(matches) == 1:
				selected_names.add(matches[0])
			elif any(is_historical_source(row, policy) for row in latest[0]["prescriptions"]):
				result["issues"].append(
					proposal_issue(
						None, "potency", "continued medicine name is ambiguous; clinician review is required"
					)
				)
		baseline = {"source_id": latest[0]["id"], "issues": []}
	if baseline["issues"] or not baseline["source_id"]:
		return result
	result["source_id"] = baseline["source_id"]
	source = next(s for s in context["previous"] if s["id"] == baseline["source_id"])
	medicines = catalog.get("medications", [])
	for old in source["prescriptions"]:
		if selected_names is not None and old.get("medication") not in selected_names:
			continue
		if not is_historical_source(old, policy):
			continue
		name = old["medication"]
		old_identity = identity(name)
		failure = None
		if not old_identity:
			failure = "medicine name is ambiguous; clinician review is required"
		elif _explicit_potency(context, old_identity["medicine"], source_potency):
			failure = (
				f"current order explicitly requests potency {source_potency}; clinician review is required"
			)
		else:
			original = next((m for m in medicines if m["medication"] == name and _allowed(m, catalog)), None)
			if original:
				result["expected_medications"].append(name)
				continue  # Retain the original whenever it is still allowed.
			candidates = []
			for medicine in medicines:
				candidate = identity(medicine.get("medication"))
				if (
					not candidate
					or candidate["potency"] != replacement_potency
					or not _allowed(medicine, catalog)
				):
					continue
				if (
					candidate["medicine"] != old_identity["medicine"]
					or candidate["pack"] != old_identity["pack"]
				):
					continue
				if (
					medicine.get("medication_class") != old.get("medication_class")
					or not old.get("dosage_form")
					or medicine.get("dosage_form") != old["dosage_form"]
				):
					continue
				generic = medicine.get("generic_name")
				if generic and identity(generic) != candidate:
					continue
				candidates.append(medicine)
			if len(candidates) != 1:
				failure = f"exactly one verified allowed {replacement_potency}-potency match is required; clinician review is required"
			else:
				medicine = candidates[0]
				code = resolve_drug_code(
					{"medication": medicine["medication"], "medication_class": medicine["medication_class"]},
					catalog,
				)
				if not code:
					failure = f"the allowed {replacement_potency}-potency medication needs one verified permitted linked Item; clinician review is required"
				else:
					result["expected_medications"].append(medicine["medication"])
					result["replacements"].append(
						{
							"historical_medication": name,
							"medication": medicine["medication"],
							"medication_class": medicine["medication_class"],
							"drug_code": code,
							"source_id": source["id"],
						}
					)
		if failure:
			result["issues"].append(
				proposal_issue(None, "potency", failure, medication=name, source_id=source["id"])
			)
	return result


def resolved_key(row, source_id, resolution):
	for match in resolution["replacements"]:
		if (
			source_id == match["source_id"]
			and row.get("medication") == match["historical_medication"]
			and row.get("medication_class") == match["medication_class"]
		):
			return match["medication_class"], match["medication"]
	return row.get("medication_class"), row.get("medication")
