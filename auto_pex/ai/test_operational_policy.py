"""Configured operational behavior; all data, persistence and network are mocked."""

import copy
import json
from unittest.mock import MagicMock, patch

import frappe

from auto_pex.ai import history, pasted_catalog, reports, workflow
from auto_pex.ai import operational_policy as ops
from auto_pex.ai import test_followup as fixtures
from auto_pex.ai.schema import DraftError, matches_route
from auto_pex.ai.settings_policy import effective_rules
from auto_pex.ai.test_followup import Base, Doc, context, encounter, settings
from auto_pex.ai.test_reports import ReportBase, file_doc, pdf


class OperationalPolicyTests(Base):
	def test_legacy_defaults_and_invalid_limits(self):
		self.assertEqual(
			ops.policy()["route"],
			{
				"sr_encounter_type": "Order",
				"sr_encounter_place": "Online",
				"sr_sales_type": "Repeat",
			},
		)
		for field, (default, minimum, maximum) in ops.LIMITS.items():
			self.assertEqual(ops.limit({}, field), default)
			for invalid in (0, minimum - 1, maximum + 1, True, 1.5, "20"):
				with self.subTest(field=field, invalid=invalid), self.assertRaises(DraftError):
					ops.limit({field: invalid}, field)
		for values in ({"report_max_total_mib": 1}, {"report_max_total_pages": 1}, {"allowed_item_uoms": []}):
			with self.assertRaises(DraftError):
				ops.policy(values)

	def test_changed_settings_are_audited_and_block_old_approval(self):
		changes = {field: default + 1 for field, (default, _, _) in ops.LIMITS.items()}
		changes.update(
			{
				"route_encounter_type": "Followup",
				"route_encounter_place": "OPD",
				"route_sales_type": "Fresh",
				"allowed_item_uoms": [{"uom": "Bottle"}],
				"payment_attachment_mappings": [],
				"prescription_print_format": "Other Encounter Format",
			}
		)
		for field, value in changes.items():
			with self.subTest(field=field):
				doc, config, _, draft = fixtures.WorkflowTests.make_review(self)
				setattr(config, field, value)
				self.assertNotEqual(draft.settings_hash, workflow.config_hash(config))
				audit = json.loads(pasted_catalog.audit_configuration(config, "mock"))
				self.assertEqual(audit["operational_policy"], ops.policy(config))
				with self.assertRaises(DraftError):
					workflow._current(draft, config, doc)
				doc.save.assert_not_called()

	def test_route_and_button_endpoint_use_saved_settings_without_secrets(self):
		config, doc = settings(), encounter()
		config.route_encounter_place = "OPD"
		self.assertFalse(matches_route(doc, config))
		with self.assertRaises(DraftError):
			workflow.assert_eligible(doc, config)
		doc.sr_encounter_place = "OPD"
		workflow.assert_eligible(doc, config)
		with (
			patch.object(workflow, "check_reviewer"),
			patch.object(workflow, "get_settings", return_value=config),
			patch.object(frappe, "get_doc", return_value=doc),
		):
			result = workflow.encounter_actions(doc.name)
			self.assertEqual(set(result), {"generate", "view"})
			self.assertTrue(result["generate"])
			config.enabled = 0
			self.assertFalse(workflow.encounter_actions(doc.name)["generate"])
			doc.check_permission.assert_called_with("read")

	def test_queue_timeout_uses_saved_value(self):
		doc, config = encounter(), settings()
		config.generation_timeout_seconds = 600
		new = MagicMock()
		new.insert.return_value.name = "MOCK-DRAFT"
		with (
			patch.object(workflow, "check_reviewer"),
			patch.object(workflow, "get_settings", return_value=config),
			patch.object(frappe, "get_all", return_value=[]),
			patch.object(frappe, "get_doc", side_effect=[doc, new]),
			patch.object(frappe, "enqueue") as enqueue,
		):
			workflow.request_draft(doc.name)
		self.assertEqual(enqueue.call_args.kwargs["timeout"], 600)

	def test_allowed_units_still_require_active_item_and_positive_conversion(self):
		config = settings()
		config.allowed_item_uoms = [{"uom": "Bottle"}, {"uom": "Box"}]
		medicine = Doc(
			name="MED-1",
			medication_class="Ayurvedic Medicine",
			dosage_form="FORM-1",
			linked_items=[Doc(item="ITEM-1", stock_uom="Bottle")],
			check_permission=MagicMock(),
		)
		self.db.get_value.return_value = 0
		with (
			patch.object(frappe, "get_doc", return_value=medicine),
			patch.object(frappe, "get_list", return_value=[]),
			patch.object(
				frappe,
				"get_all",
				return_value=[{"uom": "Box", "conversion_factor": 2}, {"uom": "PCS", "conversion_factor": 1}],
			),
		):
			with self.assertRaisesRegex(DraftError, "active linked Item"):
				history.medication_catalog(context(), settings())
			catalog = history.medication_catalog(context(), config)
			self.assertEqual(catalog["medications"][0]["drug_code_uoms"], {"ITEM-1": ["Bottle", "Box"]})
			self.db.get_value.return_value = 1
			with self.assertRaisesRegex(DraftError, "active linked Item"):
				history.medication_catalog(context(), config)
		self.db.get_value.return_value = 0
		with patch.object(frappe, "get_all", return_value=[{"uom": "Box", "conversion_factor": 0}]):
			self.assertEqual(history._linked_item_uoms(medicine.linked_items[0], config), ["Bottle"])
		config.quantity_defaults = [
			{"medication": "MED-1", "drug_code": "ITEM-1", "period": "30 Day", "dispensing_uom": "Bottle"}
		]
		self.assertEqual(effective_rules(config)["MED-1"]["repeat_dispensing"][0]["dispensing_uom"], "Bottle")
		config.allowed_item_uoms = [{"uom": "PCS"}]
		with self.assertRaises(DraftError):
			effective_rules(config)

	def test_csv_limit_rejects_and_accepts_without_truncation(self):
		csv = "medication_id,formulation\nA,Alpha\nB,Beta\n"
		with self.assertRaisesRegex(DraftError, "exceeds 1"):
			pasted_catalog.parse_catalog(csv, {"max_catalog_medications": 1})
		self.assertEqual(len(pasted_catalog.parse_catalog(csv, {"max_catalog_medications": 2})), 2)

	def test_legacy_unit_casing_matches_canonical_uom_without_changing_item(self):
		config = settings()
		config.allowed_item_uoms = [{"uom": "pcs"}]
		config.quantity_defaults = [
			{"medication": "MED-1", "drug_code": "ITEM-1", "period": "30 Day", "dispensing_uom": "PCS"}
		]
		self.assertEqual(effective_rules(config)["MED-1"]["repeat_dispensing"][0]["dispensing_uom"], "pcs")
		self.db.get_value.return_value = 0
		with patch.object(frappe, "get_all", return_value=[]):
			self.assertEqual(history._linked_item_uoms(Doc(item="ITEM-1", stock_uom="PCS"), config), ["pcs"])
		self.db.set_value.assert_not_called()


class OperationalReportTests(ReportBase):
	def test_configured_page_limit(self):
		with self.assertRaisesRegex(DraftError, "1 to 1 pages"):
			reports.inspect_file(pdf(2), {"report_max_pages": 1})
		self.assertEqual(reports.inspect_file(pdf(21), {"report_max_pages": 21}), ("application/pdf", 21))

	def test_manifest_enforces_count_total_pages_and_total_bytes(self):
		doc = encounter()
		doc.meta.fields = []
		doc.apply_fieldlevel_read_permissions = MagicMock()
		files = {name: file_doc(name) for name in ("F1", "F2")}
		with (
			patch.object(
				frappe,
				"get_doc",
				side_effect=lambda kind, name: doc if kind == "Patient Encounter" else files[name],
			),
			patch.object(frappe, "get_all", return_value=list(files.values())),
			patch.object(reports, "read_file", return_value=pdf(2)) as read,
		):
			with self.assertRaisesRegex(DraftError, "more than 1 attached"):
				reports.manifest(doc, context(), False, {"report_max_files": 1})
			read.assert_not_called()
			with self.assertRaisesRegex(DraftError, "3 pages in total"):
				reports.manifest(doc, context(), False, {"report_max_total_pages": 3})
			self.assertEqual(len(reports.manifest(doc, context(), False, {"report_max_total_pages": 4})), 2)
			read.return_value = b"x" * (600 * 1024)
			with (
				patch.object(reports, "inspect_file", return_value=("application/pdf", 1)),
				self.assertRaisesRegex(DraftError, "exceed 1 MiB"),
			):
				reports.manifest(doc, context(), False, {"report_max_total_mib": 1})

	def test_custom_payment_mapping_excludes_proof_but_keeps_explicit_clinical_file(self):
		doc = encounter()
		doc.meta.fields = []
		doc.apply_fieldlevel_read_permissions = MagicMock()
		proof, clinical = file_doc("PROOF"), file_doc("CLINICAL")
		proof.attached_to_field = clinical.attached_to_field = "custom_payment_scan"
		clinical.auto_pex_attachment_purpose = "Clinical Report"
		config = {
			"payment_attachment_mappings": [
				{"mapping_type": "Attachment Field", "value": "custom_payment_scan"}
			]
		}
		ctx = copy.deepcopy(context())
		with (
			patch.object(
				frappe,
				"get_doc",
				side_effect=lambda kind, name: doc if kind == "Patient Encounter" else clinical,
			),
			patch.object(frappe, "get_all", return_value=[proof, clinical]),
			patch.object(reports, "read_file", return_value=pdf()) as read,
		):
			result = reports.manifest(doc, ctx, False, config)
			self.assertEqual([r["file_id"] for r in result], ["CLINICAL"])
			read.assert_called_once_with(clinical, config)
		self.assertEqual(ctx["excluded_attachments"][0]["file_id"], "PROOF")

	def test_mapping_table_matches_child_fields_and_doctypes(self):
		doc = encounter()
		doc.meta.fields = [Doc(fieldtype="Table", fieldname="custom_payments")]
		doc.custom_payments = [
			Doc(
				name="CHILD",
				doctype="Custom Payment",
				receipt="/private/files/proof.pdf",
				meta=Doc(fields=[Doc(fieldtype="Attach", fieldname="receipt")]),
			)
		]
		for kind, value in (
			("Child Table Field", "custom_payments"),
			("Child DocType", "Custom Payment"),
			("Attachment Field", "receipt"),
		):
			config = {"payment_attachment_mappings": [{"mapping_type": kind, "value": value}]}
			self.assertEqual(reports._attachment_refs(doc, settings=config), [])
			self.assertEqual(len(reports._attachment_refs(doc, payment_proofs=True, settings=config)), 1)
