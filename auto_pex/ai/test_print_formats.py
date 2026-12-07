"""Render the actual prescription sections fetched read-only from Bharat."""

import unittest
from pathlib import Path

from jinja2.sandbox import SandboxedEnvironment

from auto_pex.ai.print_formats import COMMENT_PREFIX, OUTPUT, TABLES, patch_directions

FIXTURE = Path(__file__).parents[1] / "tests/fixtures/bharat_prescription_original.html"


def synthetic_document(**row_values):
	doc = {
		"sr_ayurvedic_practitioner_name": "Synthetic Ayurvedic Doctor",
		"sr_homeopathy_practitioner_name": "Synthetic Homeopathy Doctor",
		"sr_allopathy_practitioner_name": "Synthetic Allopathy Doctor",
	}
	for table in TABLES:
		doc[table] = [{"medication": "Synthetic " + table, "dosage": "1 UNIT", **row_values}]
	return doc


class PrintDirectionsTests(unittest.TestCase):
	def setUp(self):
		self.original = FIXTURE.read_text()
		self.updated = patch_directions(self.original)

	def render(self, **row_values):
		return SandboxedEnvironment().from_string(self.updated).render(doc=synthetic_document(**row_values))

	def test_saved_directions_visible_in_every_medicine_class(self):
		result = self.render(comment="Synthetic direction twice a day")
		self.assertEqual(result.count("Synthetic direction twice a day"), 3)
		self.assertEqual(result.count("1 UNIT"), 3)

	def test_saved_directions_take_precedence_over_legacy_link(self):
		result = self.render(
			comment="Current saved directions", sr_drug_instruction="Older linked instructions"
		)
		self.assertEqual(result.count("Current saved directions"), 3)
		self.assertNotIn("Older linked instructions", result)

	def test_blank_or_missing_comment_keeps_all_legacy_fallbacks(self):
		for field in ("sr_drug_instruction", "instructions", "remarks", "custom_instruction"):
			for value in (None, "", "  \n "):
				with self.subTest(field=field, comment=value):
					self.assertEqual(
						self.render(comment=value, **{field: "Legacy directions"}).count("Legacy directions"),
						3,
					)
		self.assertEqual(self.render(sr_drug_instruction="Legacy directions").count("Legacy directions"), 3)

	def test_plain_text_escaping_unicode_and_line_breaks(self):
		result = self.render(comment='पहली पंक्ति\nSecond <script>alert("x")</script> & line')
		self.assertEqual(result.count("पहली पंक्ति\nSecond &lt;script&gt;"), 3)
		self.assertNotIn("<script>", result)
		self.assertEqual(result.count("white-space: pre-line"), 3)
		self.assertIn("&amp; line", result)

	def test_missing_instructions_do_not_print_none_or_undefined(self):
		result = self.render()
		self.assertNotIn("None", result)
		self.assertNotIn("Undefined", result)
		self.assertNotIn("<strong>Instruction:</strong>", result)

	def test_idempotence_and_only_six_targeted_replacements(self):
		self.assertEqual(patch_directions(self.updated), self.updated)
		self.assertEqual(
			self.updated.replace(COMMENT_PREFIX, "").replace(OUTPUT, "{{ instr_txt }}"), self.original
		)

	def test_unexpected_or_partial_formats_are_rejected(self):
		for value in (
			"",
			None,
			self.original.replace("row.custom_instruction", "row.other_instruction", 1),
			self.original.replace("sr_allopathy_drug_prescription", "another_table"),
			self.updated.replace(COMMENT_PREFIX, "", 1),
			self.updated.replace(OUTPUT, "{{ instr_txt }}", 1),
			self.original + "{{ instr_txt }}",
		):
			with self.subTest(value=str(value)[:40]), self.assertRaises(ValueError):
				patch_directions(value)


if __name__ == "__main__":
	unittest.main()
