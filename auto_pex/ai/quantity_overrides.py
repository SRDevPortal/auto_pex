"""Read explicit, medicine-specific pack counts without interpreting clinical regimens."""

import re
from html import unescape

from frappe.utils import strip_html

from auto_pex.ai.schema import MAX_PACK_COUNT, proposal_issue

COUNT = re.compile(
	r"\b(?:pcs?|nos|bottles?|packs?|pieces?|qty|quantity)\b|\b(?:send|dispense)\b[^\n]*\d", re.I
)
SPLIT = re.compile(r"[\n;,]|(?<!\d)\.(?!\d)|\band\b", re.I)


def instruction_text(value):
	"""Preserve paragraph boundaries in rich-text instructions."""
	text = re.sub(r"<\s*(?:br\s*/?|/p|/div)\s*>", "\n", str(value or ""), flags=re.I)
	return unescape(strip_html(text))


def explicit_quantities(context, baseline, catalog=None):
	"""Accept exact names or unique product codes, preserving the instruction's source."""
	aliases = {}
	for row in baseline["prescriptions"]:
		key = row.get("medication_class"), row.get("medication")
		for name in (row.get("medication"), row.get("drug_code")):
			if not isinstance(name, str) or not name.strip():
				continue
			aliases.setdefault(name.strip(), set()).add(key)
			short = re.match(r"^[A-Za-z]+-\d+(?![\w-])", name)
			if short:
				aliases.setdefault(short[0], set()).add(key)
	patterns = [
		(
			re.compile(
				r"(?:send\s+|dispense\s+)?"
				+ re.escape(name)
				+ r"(?![\w-])\s*(?:[-\u2013\u2014]\s+|[:=]\s*)?(?:(?:qty|quantity)\s*[:=]?\s*)?"
				+ r"(?P<count>\d+)\s*(?P<unit>pcs?|nos)",
				re.I,
			),
			keys,
		)
		for name, keys in aliases.items()
	]
	current = context.get("current", {})
	sources = [current, *(s for s in context.get("previous", []) if s.get("date") == current.get("date"))]
	resolved, issues = {}, []
	for source in sources:
		fields = [*source.get("notes", {}).items(), ("instruction", source.get("instruction"))]
		for field, value in fields:
			# Keep rich-text paragraph boundaries so adjacent medicines cannot become one clause.
			text = instruction_text(value)
			for clause in SPLIT.split(text):
				if not COUNT.search(clause):
					if COUNT.search(text) and any(
						re.fullmatch(r"(?:send\s+|dispense\s+)?" + re.escape(name), clause.strip(), re.I)
						for name in aliases
					):
						issues.append(
							proposal_issue(
								None,
								"quantity_override",
								"each named medicine needs its own explicit count and unit",
								source_id=source.get("id"),
							)
						)
					continue
				clause = re.sub(
					r"^\s*repeat\s+(?:the\s+)?last\s+(?:follow[\s-]*up|prescription)\s*",
					"",
					clause,
					flags=re.I,
				).strip()
				# Current planned-pack orders have their own form/count/directions validator.
				# Do not also reject them using the older name-first PCS/Nos-only grammar.
				if catalog is not None and source is current and field in ("sr_notes", "instruction"):
					from auto_pex.ai.form_policy import current_order, medicine_form, pack_defaults

					order_context = {
						**context,
						"current": {**current, "notes": {"sr_notes": clause}, "instruction": ""},
					}
					order = current_order(order_context, catalog)
					if (
						order["targets"]
						and not order["issues"]
						and all(
							medicine_form(target, catalog) in pack_defaults(catalog)
							for target in order["targets"]
						)
					):
						continue
				matches = [(pattern.fullmatch(clause), keys) for pattern, keys in patterns]
				matches = [(match, keys) for match, keys in matches if match]
				keys = set().union(*(keys for _, keys in matches))
				authorized = field in ("sr_notes", "instruction") and (
					source is current or source.get("encounter_type") == "Followup"
				)
				if not authorized or not source.get("id") or len(keys) != 1 or not matches:
					issues.append(
						proposal_issue(
							None,
							"quantity_override",
							"quantity instruction is ambiguous; use Send <exact medicine> - <positive whole count> PCS or Nos in Order/Followup instructions",
							source_id=source.get("id"),
						)
					)
					continue
				match = matches[0][0]
				count = match["count"]
				if len(count) > 15 or not 0 < int(count) <= MAX_PACK_COUNT:
					issues.append(
						proposal_issue(
							None,
							"quantity_override",
							"explicit pack count must be a positive whole number within the ERP storage limit",
							source_id=source["id"],
						)
					)
					continue
				key = next(iter(keys))
				quantity, unit = int(count), "Nos" if match["unit"].lower() == "nos" else "PCS"
				old = resolved.get(key)
				if old and (old["planned_packs"], old["dispensing_uom"]) != (quantity, unit):
					issues.append(
						proposal_issue(
							None,
							"quantity_override",
							"conflicting explicit counts or units require clinician clarification",
							medication=key[1],
							source_id=source["id"],
						)
					)
					continue
				if not old:
					resolved[key] = {
						"medication_class": key[0],
						"medication": key[1],
						"planned_packs": quantity,
						"dispensing_uom": unit,
						"source_ids": [],
					}
				if source["id"] not in resolved[key]["source_ids"]:
					resolved[key]["source_ids"].append(source["id"])
	return list(resolved.values()), issues
