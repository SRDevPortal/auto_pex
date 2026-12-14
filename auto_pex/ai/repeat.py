"""Deterministic evidence checks for explicit unchanged repeats, before supply validation."""

import re
from html import unescape

from frappe.utils import getdate, strip_html

from auto_pex.ai.quantity_overrides import explicit_quantities, instruction_text
from auto_pex.ai.schema import proposal_issue

REPEAT = re.compile(r"\brepeat\s+(?:the\s+)?last\s+(?:follow[\s-]*up|prescription)\b", re.I)
REPEAT_DONE = re.compile(r"\brepeat\s+done\b", re.I)
REFERENCE = re.compile(
	r"\brepeat\s+(?:prescription|from|encounter)\s+(HLC-ENC-[A-Za-z0-9]+(?:-[A-Za-z0-9]+)*)\b", re.I
)
CHANGES = re.compile(
	r"\b(add|remove|omit|stop|change|replace|replacement|except|exclude|only|top\s*up|resend)\b"
	r"|\b(?:do\s+not|don['\u2019]t)\s+send\b",
	re.I,
)
ENCOUNTER_ID = re.compile(r"\bHLC-ENC-[A-Za-z0-9]+(?:-[A-Za-z0-9]+)*\b")


def validate_pack_rules(rules, allowed_units=None):
	"""Validate Item/period/unit defaults; ignore the retired count in legacy settings."""
	if not isinstance(rules, list):
		raise ValueError
	seen = set()
	for rule in rules:
		if not isinstance(rule, dict) or set(rule) - {"dispensing_quantity"} != {
			"drug_code",
			"period",
			"dispensing_uom",
		}:
			raise ValueError
		if not all(
			isinstance(rule[key], str) and rule[key].strip()
			for key in ("drug_code", "period", "dispensing_uom")
		):
			raise ValueError
		if rule["dispensing_uom"].casefold() not in {
			unit.casefold() for unit in (allowed_units if allowed_units is not None else ("PCS", "Nos"))
		}:
			raise ValueError
		key = rule["drug_code"], rule["period"]
		if key in seen:
			raise ValueError
		seen.add(key)


def medicine_key(row):
	return row.get("medication_class"), row.get("medication")


def normalized_directions(value):
	return " ".join(unescape(strip_html(str(value or ""))).split()).casefold()


def repeat_baseline(context, catalog=None):
	"""Never choose by list order, modified time, or the model's preferred medicines."""
	notes = context.get("current", {}).get("notes", {})
	order_texts = [
		instruction_text(notes.get("sr_notes")),
		instruction_text(context.get("current", {}).get("instruction")),
	]
	repeat_requests = [
		(text, match)
		for text in order_texts
		if (match := REPEAT.search(text) or REPEAT_DONE.search(text) or REFERENCE.search(text))
	]
	if not repeat_requests:
		return {"mode": "other", "source_id": None, "issues": []}
	result = {"mode": "unchanged_repeat", "source_id": None, "issues": []}
	all_notes = "\n".join(instruction_text(value) for value in notes.values())
	all_notes += "\n" + order_texts[1]
	for source in context.get("previous", []):
		if source.get("date") == context.get("current", {}).get("date"):
			all_notes += "\n" + "\n".join(
				instruction_text(value) for value in source.get("notes", {}).values()
			)
			all_notes += "\n" + instruction_text(source.get("instruction"))
	# "No change in condition" is not an instruction to change medication or negate a repeat.
	change_text = re.sub(r"\b(?:no|without)\s+(?:clinical\s+)?changes?\b", "", all_notes, flags=re.I)
	negated_repeat = any(
		re.search(
			r"\b(?:no|not|never|don['\u2019]t)\s+(?:(?:advised|recommended|allowed)\s+to\s+)?$",
			text[: match.start()],
			re.I,
		)
		for text, match in repeat_requests
	)
	if CHANGES.search(change_text) or negated_repeat:
		result["issues"].append(
			proposal_issue(
				None,
				"repeat_baseline",
				"repeat instructions include changes or exclusions; clinician clarification is required",
			)
		)
		return result
	sources = [s for s in context.get("previous", []) if s.get("docstatus") == 1 and s.get("prescriptions")]
	selected = {match[1] for text in order_texts for match in REFERENCE.finditer(text)}
	if selected:
		matches = [s for s in sources if s["id"] in selected]
		if len(selected) != 1 or len(matches) != 1:
			result["issues"].append(
				proposal_issue(
					None,
					"repeat_baseline",
					"choose exactly one submitted prescription from the supplied patient history; the requested reference is unavailable, unsubmitted or conflicting",
				)
			)
			return result
		baseline = matches[0]
	elif any(REPEAT_DONE.search(text) for text in order_texts) and not any(
		REPEAT.search(text) for text in order_texts
	):
		result["mode"] = "unresolved_repeat"
		result["issues"].append(
			proposal_issue(
				None,
				"repeat_baseline",
				"REPEAT DONE does not identify the intended prescription. Choose a submitted reference, enter 'Repeat prescription <encounter ID>' in the current encounter instructions, then regenerate.",
				allowed_values=[
					s["id"] for s in sorted(sources, key=lambda s: getdate(s["date"]), reverse=True)
				],
			)
		)
		return result
	if not sources:
		result["issues"].append(
			proposal_issue(None, "repeat_baseline", "no submitted prior prescription is available")
		)
		return result
	latest_date = max(getdate(s["date"]) for s in sources)
	latest = [baseline] if selected else [s for s in sources if getdate(s["date"]) == latest_date]
	if len(latest) != 1:
		result["issues"].append(
			proposal_issue(
				None,
				"repeat_baseline",
				"multiple submitted prescriptions share the latest date; select the intended plan before regeneration",
			)
		)
		return result
	if not selected and any(
		s.get("docstatus") == 0 and s.get("prescriptions") and getdate(s["date"]) >= latest_date
		for s in context.get("previous", [])
	):
		result["issues"].append(
			proposal_issue(
				None,
				"repeat_baseline",
				"a newer unsubmitted prescription requires reconciliation with the latest submitted plan",
			)
		)
		return result
	baseline = latest[0]
	result.update(
		source_id=baseline["id"],
		date=baseline["date"],
		medicines=[
			{"medication_class": row.get("medication_class"), "medication": row.get("medication")}
			for row in baseline["prescriptions"]
		],
	)
	if any(
		not isinstance(row["medication"], str) or not row["medication"].strip() for row in result["medicines"]
	):
		result["issues"].append(
			proposal_issue(
				None, "repeat_baseline", "the selected prescription contains an unresolved Medication ID"
			)
		)
	if not result["issues"]:
		names = [row["medication"].strip().casefold() for row in result["medicines"]]
		if len(names) != len(set(names)):
			result["issues"].append(
				proposal_issue(
					None,
					"repeat_baseline",
					"the selected prescription has duplicate medicines; reconcile the intended rows before repeating",
				)
			)
	if not result["issues"]:
		result["quantity_overrides"], quantity_issues = explicit_quantities(context, baseline, catalog)
		result["issues"].extend(quantity_issues)
		if result["quantity_overrides"] and not quantity_issues:
			result["mode"] = "repeat_with_quantity_overrides"
	return result


def evidence_issues(proposal, context, source_ids, catalog=None):
	"""Check medicine membership and cited prescription contents, not just ID existence."""
	from auto_pex.ai.form_policy import current_order, medicine_form, pack_defaults
	from auto_pex.ai.potency import repeat_resolution, resolved_key

	order = current_order(context, catalog or {})
	resolution = repeat_resolution(context, catalog or {})
	baseline = (
		repeat_baseline(context, catalog) if not order["exclusive"] else {"source_id": None, "issues": []}
	)
	issues = [*baseline["issues"], *resolution["issues"]]
	rows = proposal.get("items")
	if not isinstance(rows, list):
		return issues
	rows = [(index, row) for index, row in enumerate(rows, 1) if isinstance(row, dict)]
	if proposal.get("outcome") == "draft":
		for name in resolution["expected_medications"]:
			if not any(row.get("medication") == name for _, row in rows):
				issues.append(
					proposal_issue(
						None,
						"potency",
						"repeat must use the currently resolved allowed medication",
						medication=name,
					)
				)
	previous = {s["id"]: s for s in context.get("previous", [])}
	overrides = (
		{medicine_key(row): row for row in baseline.get("quantity_overrides", [])}
		if not baseline["issues"]
		else {}
	)
	if baseline["source_id"] and not baseline["issues"] and proposal.get("outcome") == "draft":
		baseline_rows = previous[baseline["source_id"]]["prescriptions"]
		expected = {resolved_key(row, baseline["source_id"], resolution) for row in baseline["medicines"]}
		actual = {
			medicine_key(row)
			for _, row in rows
			if isinstance(row.get("medication"), str) and isinstance(row.get("medication_class"), str)
		}
		for category, medication in sorted(expected - actual):
			issues.append(
				proposal_issue(
					None,
					"items",
					"medication from the intended repeat prescription is missing",
					medication=medication,
					medication_class=category,
					source_id=baseline["source_id"],
				)
			)
		for index, row in rows:
			if not all(isinstance(row.get(field), str) for field in ("medication", "medication_class")):
				continue
			if medicine_key(row) not in expected:
				issues.append(
					proposal_issue(
						index,
						"medication",
						"not in the intended unchanged repeat prescription",
						source_id=baseline["source_id"],
					)
				)
			elif isinstance(row.get("source_ids"), list) and baseline["source_id"] not in row["source_ids"]:
				issues.append(
					proposal_issue(
						index,
						"source_ids",
						"must cite the selected repeat prescription",
						source_id=baseline["source_id"],
					)
				)
			old = next(
				(
					old
					for old in baseline_rows
					if resolved_key(old, baseline["source_id"], resolution) == medicine_key(row)
				),
				None,
			)
			if old:
				for field in ("dosage", "dosage_form"):
					if field == "dosage" and medicine_form(row, catalog or {}) in pack_defaults(
						catalog or {}
					):
						continue
					if old.get(field) and row.get(field) != old[field]:
						issues.append(
							proposal_issue(
								index,
								field,
								"changed from the intended unchanged repeat without a current override",
								source_id=baseline["source_id"],
							)
						)
				directions = old.get("comment") or old.get("sr_drug_instruction") or old.get("instruction")
				if directions and normalized_directions(row.get("instruction")) != normalized_directions(
					directions
				):
					issues.append(
						proposal_issue(
							index,
							"instruction",
							"directions differ from the intended unchanged repeat; verify and document the change",
							source_id=baseline["source_id"],
						)
					)
	for index, row in rows:
		refs = row.get("source_ids")
		override = (
			overrides.get(medicine_key(row))
			if all(isinstance(row.get(f), str) for f in ("medication_class", "medication"))
			else None
		)
		if override and (
			not isinstance(refs, list) or not any(ref in refs for ref in override["source_ids"])
		):
			issues.append(
				proposal_issue(
					index,
					"source_ids",
					"must cite the current instruction supporting the quantity override",
					allowed_values=override["source_ids"],
				)
			)
		if isinstance(refs, list):
			for ref in refs:
				if (
					isinstance(ref, str)
					and ref in previous
					and not (override and ref in override["source_ids"])
					and not any(
						resolved_key(old, ref, resolution) == medicine_key(row)
						for old in previous[ref]["prescriptions"]
					)
				):
					issues.append(
						proposal_issue(
							index,
							"source_ids",
							"cited prescription does not contain this medication",
							source_id=ref,
						)
					)
		text = row.get("rationale")
		if isinstance(text, str):
			for ref in sorted(
				set(ENCOUNTER_ID.findall(text))
				| {ref for ref in previous if re.search(r"(?<![\w-])" + re.escape(ref) + r"(?![\w-])", text)}
			):
				if ref not in source_ids:
					issues.append(
						proposal_issue(
							index, "rationale", "mentions an encounter absent from supplied history"
						)
					)
				elif (
					ref in previous
					and not (override and ref in override["source_ids"])
					and not any(
						resolved_key(old, ref, resolution) == medicine_key(row)
						for old in previous[ref]["prescriptions"]
					)
				):
					issues.append(
						proposal_issue(
							index,
							"rationale",
							"cited prescription does not contain this medication",
							source_id=ref,
						)
					)
	return issues


def pack_issues(proposal, catalog, context):
	"""Retain configured repeat unit checks independently of the retired count."""
	from auto_pex.ai.form_policy import form_rules, medicine_form

	baseline = repeat_baseline(context, catalog)
	if not baseline["source_id"] or baseline["issues"]:
		return []
	issues = []
	overrides = {medicine_key(row): row for row in baseline.get("quantity_overrides", [])}
	for index, row in enumerate(proposal.get("items", []), 1):
		if not isinstance(row, dict) or not isinstance(row.get("medication"), str):
			continue
		if medicine_form(row, catalog) in form_rules(catalog):
			continue  # Planned packs are validated independently of optional dispensing fields.
		if not row.get("dispensing_uom"):
			continue
		override = overrides.get(medicine_key(row)) if isinstance(row.get("medication_class"), str) else None
		if override:
			for field in ("dispensing_uom",):
				if row.get(field) != override[field]:
					issues.append(
						proposal_issue(
							index,
							field,
							"differs from the explicit current quantity instruction",
							expected_value=override[field],
							source_id=override["source_ids"][0],
						)
					)
			continue
		rules = catalog.get("rules", {}).get(row["medication"], {}).get("repeat_dispensing", [])
		for rule in rules:
			if row.get("drug_code") == rule["drug_code"] and row.get("period") == rule["period"]:
				for field in ("dispensing_uom",):
					if field == "dispensing_uom" and not row.get(field):
						continue
					if row.get(field) != rule[field]:
						issues.append(
							proposal_issue(
								index,
								field,
								"differs from the configured unchanged-repeat pack rule",
								expected_value=rule[field],
							)
						)
	return issues
