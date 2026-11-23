"""Payment proofs, clinical report retention and pre-generation audit regressions."""

import copy
import json
from unittest.mock import MagicMock, patch

import frappe

from auto_pex.ai import history, pasted_catalog, provider, reports, workflow
from auto_pex.ai import test_followup as followup
from auto_pex.ai.schema import DraftError
from auto_pex.ai.test_followup import Base, Doc, context, encounter, settings
from auto_pex.ai.test_reports import file_doc, pdf, source


def payment_encounter():
	doc = encounter()
	doc.apply_fieldlevel_read_permissions = MagicMock()
	doc.meta.fields = [Doc(fieldtype="Table", fieldname="enc_multi_payments")]
	doc.enc_multi_payments = [
		Doc(
			name="PAYMENT-ROW",
			doctype="SR Multi Mode Payment",
			mmp_payment_proof="/private/files/proof.pdf",
			meta=Doc(fields=[Doc(fieldtype="Attach", fieldname="mmp_payment_proof")]),
		)
	]
	return doc


class ReportScopeTests(Base):
	def test_missing_and_temporary_parent_payment_proofs_are_not_resolved(self):
		for matches in ([], [file_doc("PROOF", "new-patient-encounter-temp")]):
			with self.subTest(matches=bool(matches)):
				doc = payment_encounter()
				doc.name = "PREV-1"
				current = encounter()
				current.apply_fieldlevel_read_permissions = MagicMock()

				def get_all(kind, filters, **kwargs):
					return matches if "file_url" in filters else []

				with (
					patch.object(
						frappe, "get_doc", side_effect=lambda kind, name: doc if name == "PREV-1" else current
					),
					patch.object(frappe, "get_all", side_effect=get_all) as query,
					patch.object(reports, "read_file") as read,
				):
					self.assertEqual(reports.manifest(current, context()), [])
				read.assert_not_called()
				self.assertTrue(
					all("file_url" not in call.kwargs["filters"] for call in query.call_args_list)
				)

	def test_legacy_fields_and_payment_doctypes_are_excluded(self):
		doc = payment_encounter()
		for field in reports.PAYMENT_PROOF_FIELDS:
			doc.meta.fields.append(Doc(fieldtype="Attach", fieldname=field))
			setattr(doc, field, "/private/files/proof.pdf")
		doc.meta.fields.append(Doc(fieldtype="Table", fieldname="legacy_payments"))
		doc.legacy_payments = [
			Doc(
				name="LEGACY",
				doctype="SR Patient Payment View",
				receipt="/private/files/receipt.pdf",
				meta=Doc(fields=[Doc(fieldtype="Attach", fieldname="receipt")]),
			)
		]
		self.assertEqual(reports._attachment_refs(doc), [])
		self.assertEqual(len(reports._attachment_refs(doc, payment_proofs=True)), 5)

	def test_sidebar_proofs_do_not_hide_clinical_reports_or_consume_limit(self):
		doc = payment_encounter()
		proofs = [file_doc(f"PROOF-{i}") for i in range(25)]
		for proof in proofs:
			proof.file_url = "/private/files/proof.pdf"
		# URL identifies proofs even if their File field linkage was lost.
		proofs[0].attached_to_field = "mmp_payment_proof"
		proofs[0].file_url = "/private/files/other-proof.pdf"
		report = file_doc()
		with (
			patch.object(
				frappe,
				"get_doc",
				side_effect=lambda kind, name: doc if kind == "Patient Encounter" else report,
			),
			patch.object(frappe, "get_all", return_value=[*proofs, report]) as query,
			patch.object(reports, "read_file", return_value=pdf()) as read,
		):
			result = reports.manifest(doc, context(), local_history=False)
		self.assertEqual([item["file_id"] for item in result], ["F1"])
		read.assert_called_once_with(report)
		self.assertEqual(query.call_args.kwargs["limit_page_length"], 0)

	def test_explicit_clinical_reference_preserves_shared_payment_file(self):
		doc = payment_encounter()
		doc.meta.fields.append(Doc(fieldtype="Table", fieldname="reports"))
		doc.reports = [
			Doc(
				name="REPORT-ROW",
				doctype="SR Medical Report",
				report="/private/files/proof.pdf",
				meta=Doc(fields=[Doc(fieldtype="Attach", fieldname="report")]),
			)
		]
		file = file_doc()
		file.file_url = "/private/files/proof.pdf"
		file.attached_to_field = "mmp_payment_proof"
		with (
			patch.object(
				frappe, "get_doc", side_effect=lambda kind, name: doc if kind == "Patient Encounter" else file
			),
			patch.object(frappe, "get_all", return_value=[file]),
			patch.object(reports, "read_file", return_value=pdf()),
		):
			result = reports.manifest(doc, context(), local_history=False)
		self.assertEqual(len(result), 1)
		self.assertTrue(any(ref.get("child_field") == "report" for ref in result[0]["references"]))

	def test_missing_clinical_report_blocks_with_precise_source_and_no_url(self):
		doc = payment_encounter()
		doc.meta.fields.append(Doc(fieldtype="Attach", fieldname="clinical_report"))
		doc.clinical_report = "/private/files/sensitive-name.pdf"
		for matches, visible in (
			([], False),
			([file_doc("OTHER", "UNRELATED")], False),
			([file_doc("OTHER", "UNRELATED")], True),
		):
			with (
				self.subTest(matches=bool(matches), visible=visible),
				patch.object(frappe, "get_doc", return_value=doc),
				patch.object(
					frappe,
					"get_all",
					side_effect=lambda kind, filters, **kw: matches if "file_url" in filters else [],
				),
				patch.object(frappe, "has_permission", return_value=visible),
				self.assertRaises(DraftError) as error,
			):
				reports.manifest(doc, context(), local_history=False)
			self.assertIn("CURRENT", str(error.exception))
			self.assertIn("clinical_report", str(error.exception))
			self.assertNotIn("sensitive-name", str(error.exception))
			self.assertEqual(error.exception.report_failure["file_ids"], ["OTHER"] if visible else [])

	def test_unreadable_report_and_extraction_errors_identify_file(self):
		doc = payment_encounter()
		file = file_doc()
		with (
			patch.object(
				frappe, "get_doc", side_effect=lambda kind, name: doc if kind == "Patient Encounter" else file
			),
			patch.object(frappe, "get_all", return_value=[file]),
			patch.object(reports, "read_file", side_effect=DraftError("Cannot read storage")),
			self.assertRaisesRegex(DraftError, "F1") as error,
		):
			reports.manifest(doc, context(), local_history=False)
		self.assertEqual(error.exception.report_failure["references"][0]["encounter"], "CURRENT")
		with (
			patch.object(frappe, "get_doc", return_value=file),
			patch.object(reports, "read_file", return_value=pdf()),
			patch.object(provider, "extract_report", side_effect=DraftError("Unreadable content")),
			self.assertRaisesRegex(DraftError, "F1"),
		):
			reports.extract({"attached_reports": [source()]}, settings(), MagicMock())

	def test_history_persists_authorized_context_before_attachment_validation(self):
		config = settings()
		config.history_source = "Local read-only API"
		config.history_days, config.history_limit = 365, 20
		saved = []
		with (
			patch.object(history, "get_history", return_value=context()),
			patch.object(history, "normalize_history", return_value=context()),
			patch.object(reports, "manifest", side_effect=DraftError("Missing clinical report")),
			self.assertRaises(DraftError),
		):
			history.fetch_history(
				encounter(), config, persist_context=lambda value: saved.append(copy.deepcopy(value))
			)
		self.assertEqual(saved[0]["previous"][0]["id"], "PREV-1")
		self.assertEqual(saved[0]["investigation_source"], "Local read-only API")

	def test_failed_generation_keeps_snapshots_after_reload_and_redacts_unknown_errors(self):
		for failure in ("history", "attachment_validation", "catalog_validation", "unexpected"):
			with self.subTest(failure=failure):
				doc, config, clinical, initial = followup.WorkflowTests.make_review(self)
				initial.status, initial.requested_by = "Queued", "reviewer"
				initial.context_json = ""
				stored = copy.deepcopy(initial)

				def persist(draft):
					nonlocal stored
					stored = copy.deepcopy(draft)

				def fetch(doc, settings, *, persist_context):
					self.assertTrue(stored.configuration_json)
					if failure == "history":
						raise DraftError("History unavailable")
					persist_context(clinical)
					if failure == "unexpected":
						raise RuntimeError("secret-remote-response")
					if failure == "attachment_validation":
						with reports.report_source(
							[
								{
									"encounter": "PREV-1",
									"field": "reports",
									"row": "ROW",
									"child_field": "report",
								}
							],
							["F1"],
						):
							raise DraftError("Missing clinical report")
					return clinical

				with (
					patch.object(frappe, "set_user"),
					patch.object(workflow, "check_reviewer"),
					patch.object(workflow, "get_settings", return_value=config),
					patch.object(frappe, "cache", MagicMock()),
					patch.object(workflow, "_persist", side_effect=persist),
					patch.object(
						frappe,
						"get_doc",
						side_effect=lambda kind, *a, **kw: doc
						if kind == "Patient Encounter"
						else copy.deepcopy(stored),
					),
					patch.object(history, "fetch_history", side_effect=fetch),
					patch.object(history, "medication_catalog", side_effect=DraftError("Catalog invalid")),
					patch.object(provider, "generate") as generate,
				):
					workflow.generate_draft("DRAFT")
				self.assertEqual(stored.status, "Failed")
				audit = json.loads(stored.context_json)
				self.assertEqual(
					audit["failure"]["stage"], "attachment_validation" if failure == "unexpected" else failure
				)
				self.assertEqual(audit["failure"]["encounter"], "CURRENT")
				self.assertEqual(json.loads(stored.configuration_json)["catalog_limit"], 150)
				self.assertNotIn("test-secret", stored.configuration_json)
				self.assertNotIn("secret-remote-response", stored.failure_reason + stored.context_json)
				if failure != "history":
					self.assertEqual(audit["previous"][0]["id"], "PREV-1")
				if failure == "attachment_validation":
					self.assertEqual(audit["failure"]["file_ids"], ["F1"])
				generate.assert_not_called()
				doc.save.assert_not_called()

	def test_authorization_failure_records_stage_without_fetching_clinical_data(self):
		doc, config, clinical, draft = followup.WorkflowTests.make_review(self)
		draft.status, draft.requested_by, draft.context_json = "Queued", "reviewer", ""
		with (
			patch.object(frappe, "get_doc", return_value=draft),
			patch.object(frappe, "set_user") as set_user,
			patch.object(workflow, "check_reviewer", side_effect=frappe.PermissionError),
			patch.object(history, "fetch_history") as fetch,
		):
			workflow.generate_draft("DRAFT")
		self.assertEqual(draft.status, "Failed")
		self.assertEqual(json.loads(draft.context_json)["failure"]["stage"], "authorization")
		fetch.assert_not_called()
		self.assertEqual(set_user.call_args.args, ("reviewer",))

	def test_catalog_boundaries_across_parser_settings_and_worker(self):
		for count in (111, 150, 151):
			config = settings()
			config.medicine_catalog = "medication_id,formulation\n" + "".join(
				f"MED-{i},Synthetic\n" for i in range(1, count + 1)
			)
			config.additional_medications = "MED-1\nMED-1"
			with (
				patch.object(
					frappe,
					"get_doc",
					side_effect=lambda kind, name: Doc(
						name=name, medication_class="Ayurvedic Medicine", check_permission=MagicMock()
					),
				),
				patch.object(frappe, "get_list", return_value=[]),
			):
				for path, call in (
					("parser", lambda: pasted_catalog.parse_catalog(config.medicine_catalog)),
					("settings", lambda: pasted_catalog.validate_settings_content(config)),
					("worker", lambda: history.medication_catalog(context(), config)["medications"]),
				):
					with self.subTest(count=count, path=path):
						if count <= 150:
							self.assertEqual(len(call()), count)
						else:
							with self.assertRaisesRegex(DraftError, "150"):
								call()
