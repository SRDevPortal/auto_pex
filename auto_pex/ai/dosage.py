"""Bounded comparison of explicit daily frequency with ERP dosage schedules."""

import math
import re

from auto_pex.ai.form_policy import medicine_form, pack_defaults
from auto_pex.ai.schema import proposal_issue

FREQUENCIES = (
	(1, re.compile(r"\b(?:once\s+(?:a\s+day|daily)|one\s+time\s+(?:a\s+day|daily))\b", re.I)),
	(2, re.compile(r"\b(?:twice\s+(?:a\s+day|daily)|two\s+times\s+(?:a\s+day|daily))\b", re.I)),
	(3, re.compile(r"\bthree\s+times\s+(?:a\s+day|daily)\b", re.I)),
	(4, re.compile(r"\bfour\s+times\s+(?:a\s+day|daily)\b", re.I)),
)


def dosage_issues(proposal, catalog):
	"""Do not interpret pack counts as frequency or silently choose another dosage."""
	definitions = {row["name"]: row for row in catalog.get("dosage_definitions", [])}
	issues = []
	for index, row in enumerate(proposal.get("items", []), 1):
		if not isinstance(row, dict) or not isinstance(row.get("instruction"), str):
			continue
		frequencies = {count for count, pattern in FREQUENCIES if pattern.search(row["instruction"])}
		if medicine_form(row, catalog) in pack_defaults(catalog):
			# UNIT is a pack count for these forms, never administration frequency.
			if len(frequencies) > 1:
				issues.append(
					proposal_issue(
						index,
						"instruction",
						"written administration frequencies conflict; clarify the directions",
					)
				)
			continue
		if not frequencies:
			continue
		dosage = row.get("dosage")
		definition = definitions.get(dosage) if isinstance(dosage, str) else None
		schedule = definition.get("schedule") if definition else None
		if not schedule:
			issues.append(
				proposal_issue(
					index,
					"dosage",
					"directions state a daily frequency but the ERP dosage schedule is empty or unavailable; select a configured dosage matching the directions",
				)
			)
			continue
		active = 0
		try:
			for dose in schedule:
				strength = float(dose.get("strength"))
				if isinstance(dose.get("strength"), bool) or not math.isfinite(strength) or strength < 0:
					raise ValueError
				active += strength > 0
		except (TypeError, ValueError, AttributeError, OverflowError):
			issues.append(
				proposal_issue(
					index,
					"dosage",
					"the ERP dosage schedule cannot verify the stated daily frequency; review its entries",
				)
			)
			continue
		if len(frequencies) != 1 or active not in frequencies:
			issues.append(
				proposal_issue(
					index,
					"dosage",
					"the number of nonzero ERP dosage entries does not match the stated daily frequency; reconcile dosage and directions",
				)
			)
	return issues
