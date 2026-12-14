"""Payment proofs, clinical report retention and pre-generation audit regressions."""

import copy
import io
import json
from unittest.mock import MagicMock, patch

import frappe
from PIL import Image

from auto_pex.ai import history, pasted_catalog, provider, reports, storage, workflow
from auto_pex.ai import test_followup as followup
from auto_pex.ai.schema import DraftError
from auto_pex.ai.test_followup import Base, Doc, catalog, context, encounter, proposal, settings
from auto_pex.ai.test_reports import ReportBase, extraction, file_doc, pdf, source
from auto_pex.ai.test_storage import URL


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


class ReportScopeTests(ReportBase):
	def mixed_files(self):
		previous = payment_encounter()
		previous.name = "PREV-1"
		# The legacy payment row refers to a different upload; URL matching cannot identify it.
		previous.enc_multi_payments[0].mmp_payment_proof = "s3://clinic/separate-proof.jpg"
		proof = file_doc("c0cff253dd", "PREV-1")
		proof.file_url = URL.replace("report.pdf", "proof.jpeg")
		proof.file_name = "proof.jpeg"
		proof.auto_pex_attachment_purpose = "Payment Proof"
		report = file_doc("db34cf0c08", "PREV-1")
		report.file_url = URL
		return previous, {proof.name: proof, report.name: report}

	def test_confirmed_payment_purpose_excludes_untagged_sidebar_proof(self):
		previous, files = self.mixed_files()
		clinical = context()
		current = encounter()
		current.apply_fieldlevel_read_permissions = MagicMock()
		with (
			patch.object(
				frappe,
				"get_doc",
				side_effect=lambda kind, name: files[name]
				if kind == "File"
				else previous
				if name == "PREV-1"
				else current,
			),
			patch.object(
				frappe,
				"get_all",
				side_effect=lambda kind, filters, **kw: list(files.values())
				if filters.get("attached_to_name") == "PREV-1"
				else [],
			),
			patch.object(storage, "read_external", return_value=pdf()) as read,
		):
			result = reports.manifest(current, clinical)
		self.assertEqual([row["file_id"] for row in result], ["db34cf0c08"])
		read.assert_called_once_with(URL, reports.MAX_FILE_BYTES)
		self.assertEqual(
			clinical["excluded_attachments"],
			[
				{
					"file_id": "c0cff253dd",
					"encounter": "PREV-1",
					"reason": "payment_proof",
					"source": reports.PURPOSE_FIELD,
				}
			],
		)
		self.assertNotIn("sig=", json.dumps(clinical))

	def test_filename_or_image_extension_never_excludes_a_clinical_scan(self):
		previous, files = self.mixed_files()
		report = files["db34cf0c08"]
		report.file_name = "payment-proof.jpeg"
		report.file_url = URL.replace("report.pdf", "scan.jpeg")
		report.auto_pex_attachment_purpose = "Clinical Report"
		content = io.BytesIO()
		Image.new("RGB", (40, 40), "white").save(content, format="JPEG")
		with (
			patch.object(
				frappe,
				"get_doc",
				side_effect=lambda kind, name: previous if kind == "Patient Encounter" else files[name],
			),
			patch.object(frappe, "get_all", return_value=list(files.values())),
			patch.object(reports, "read_file", return_value=content.getvalue()) as read,
		):
			result = reports.manifest(previous, context(), local_history=False)
		self.assertEqual([row["file_id"] for row in result], ["db34cf0c08"])
		self.assertEqual(result[0]["mime"], "image/jpeg")
		read.assert_called_once_with(report, None)

	def test_explicit_payment_purpose_on_child_file_is_excluded(self):
		doc = encounter()
		doc.apply_fieldlevel_read_permissions = MagicMock()
		doc.meta.fields = [Doc(fieldtype="Table", fieldname="reports")]
		doc.reports = [
			Doc(
				name="ROW",
				doctype="SR Medical Report",
				report=URL,
				meta=Doc(fields=[Doc(fieldtype="Attach", fieldname="report")]),
			)
		]
		proof = file_doc("PROOF", "ROW")
		proof.attached_to_doctype = "SR Medical Report"
		proof.auto_pex_attachment_purpose = "Payment Proof"
		with (
			patch.object(frappe, "get_doc", return_value=doc),
			patch.object(
				frappe,
				"get_all",
				side_effect=lambda kind, filters, **kw: [proof] if "file_url" in filters else [],
			),
			patch.object(reports, "read_file") as read,
		):
			self.assertEqual(reports.manifest(doc, context(), local_history=False), [])
		read.assert_not_called()

	def test_reclassified_payment_proof_blocks_extraction_before_download(self):
		proof = file_doc()
		proof.auto_pex_attachment_purpose = "Payment Proof"
		with (
			patch.object(frappe, "get_doc", return_value=proof),
			patch.object(reports, "read_file") as read,
			self.assertRaisesRegex(DraftError, "Payment Proof"),
		):
			reports.extract({"attached_reports": [source()]}, settings(), MagicMock())
		read.assert_not_called()

	def test_mixed_attachment_workflow_generates_review_draft_or_names_failed_pdf(self):
		for readable in (True, False):
			with self.subTest(readable=readable):
				doc, config, clinical, draft = followup.WorkflowTests.make_review(self)
				doc.apply_fieldlevel_read_permissions = MagicMock()
				previous, files = self.mixed_files()
				config.history_source = "Local read-only API"
				config.history_days, config.history_limit = 365, 20
				draft.settings_hash = workflow.config_hash(config)
				draft.status, draft.requested_by = "Queued", "reviewer"
				draft.items, draft.original_response = [], ""

				def get_doc(kind, name, **kwargs):
					if kind == "File":
						return files[name]
					if kind == "Patient Encounter":
						return previous if name == "PREV-1" else doc
					return draft

				with (
					patch.object(frappe, "get_doc", side_effect=get_doc),
					patch.object(
						frappe,
						"get_all",
						side_effect=lambda kind, filters, **kw: list(files.values())
						if filters.get("attached_to_name") == "PREV-1"
						else [],
					),
					patch.object(frappe, "set_user"),
					patch.object(frappe, "cache", MagicMock()),
					patch.object(workflow, "check_reviewer"),
					patch.object(workflow, "get_settings", return_value=config),
					patch.object(history, "get_history", side_effect=lambda *a: context()),
					patch.object(history, "medication_catalog", return_value=catalog()),
					patch.object(
						storage,
						"read_external",
						return_value=pdf(),
						side_effect=None
						if readable
						else DraftError("Interakt denied access; signed link expired"),
					) as download,
					patch.object(
						provider, "extract_report", return_value=(extraction(), "EXTRACTION", {})
					) as extract,
					patch.object(
						provider, "generate", return_value=(proposal(), "DRAFT-RESPONSE", {})
					) as generate,
				):
					workflow.generate_draft("DRAFT")
				self.assertTrue(all(call.args[0] == URL for call in download.call_args_list))
				audit = json.loads(draft.context_json)
				self.assertEqual(audit["excluded_attachments"][0]["file_id"], "c0cff253dd")
				if readable:
					self.assertEqual(draft.status, "Needs Review", draft.get("failure_reason"))
					self.assertEqual(audit["attached_reports"][0]["file_id"], "db34cf0c08")
					self.assertEqual(extract.call_args.args[0]["file_id"], "db34cf0c08")
					generate.assert_called_once()
					self.assertEqual(len(draft.items), 1)
					self.assertEqual(draft.response_id, "DRAFT-RESPONSE")
				else:
					self.assertEqual(draft.status, "Failed")
					self.assertIn("db34cf0c08", draft.failure_reason)
					self.assertIn("signed link expired", draft.failure_reason)
					self.assertNotIn("sig=", draft.failure_reason)
					self.assertEqual(audit["failure"]["file_ids"], ["db34cf0c08"])
					self.assertEqual(draft.items, [])
					extract.assert_not_called()
					generate.assert_not_called()
				self.assertIsNone(doc.get("drug_prescription"))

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
		read.assert_called_once_with(report, None)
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
						name=name,
						medication_class="Ayurvedic Medicine",
						linked_items=[Doc(item="ITEM-1", stock_uom="Nos")],
						check_permission=MagicMock(),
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
