"""Rollback-only smoke check on an initialized site; never calls OpenAI or starts jobs.

Run: bench --site SITE execute auto_pex.ai.test_site_integration.run
"""

from unittest.mock import patch
from uuid import uuid4

import frappe
from frappe.utils import now_datetime

from auto_pex.ai import history, pasted_catalog, provider, workflow
from auto_pex.ai.schema import TABLES


def run():
	prefix = "AUTO-PEX-TEST-" + uuid4().hex[:10]
	original_user = frappe.session.user
	frappe.set_user("Administrator")
	frappe.db.savepoint("auto_pex_smoke")
	try:
		# Route settings now validate their Link against the site's sales-type master.
		if not frappe.db.exists("SR Sales Type", "Repeat"):
			frappe.get_doc(
				{"doctype": "SR Sales Type", "name": "Repeat", "sr_sales_type_name": "Repeat", "is_active": 1}
			).db_insert()
		content_checks = _check_pasted_settings(prefix)
		content_checks.update(_check_operational_settings())
		# Low-level inserts isolate fixtures from unrelated patient/encounter messaging hooks.
		patient = frappe.get_doc(
			{
				"doctype": "Patient",
				"name": prefix,
				"first_name": "Synthetic AI Test",
				"patient_name": "Synthetic AI Test",
				"medical_history": "Synthetic history",
			}
		)
		patient.db_insert()
		for suffix, date in (
			("PREVIOUS", "2026-01-01"),
			("FOLLOWUP", "2026-01-15"),
			("CURRENT", "2026-02-01"),
			("CANCELLED", "2026-01-02"),
		):
			record = frappe.get_doc(
				{
					"doctype": "Patient Encounter",
					"name": prefix + "-" + suffix,
					"patient": patient.name,
					"encounter_date": date,
					"creation": "2026-01-01" if suffix != "CURRENT" else "2026-02-01",
					"modified": now_datetime(),
					"docstatus": 2 if suffix == "CANCELLED" else 0,
					"sr_encounter_type": "Followup" if suffix == "FOLLOWUP" else "Order",
					"sr_encounter_place": "Online",
					"sr_sales_type": "Repeat",
					"sr_encounter_status": "Draft",
					"sr_notes": "Synthetic clinical update",
					"sr_investigations": "Synthetic investigation result " + suffix,
					"auto_pex_notes_ready": 1,
				}
			)
			record.db_insert()
			if suffix == "PREVIOUS":
				for table in TABLES.values():
					child = record.append(
						table,
						{
							"medication": prefix + "-MED",
							"dosage": "Synthetic dose",
							"period": "Synthetic duration",
							"dosage_form": "Synthetic form",
							"auto_pex_dispensing_quantity": 42.5,
							"auto_pex_dispensing_uom": "Nos",
							"comment": "Synthetic administration instruction",
						},
					)
					child.db_insert()
		current = prefix + "-CURRENT"
		lab_checks = _check_laboratory_history(prefix, patient, current)
		report_checks = _check_attached_reports(prefix, current)
		result = history.get_history(current)
		assert len(result["previous"]) == 2
		previous = next(row for row in result["previous"] if row["id"].endswith("-PREVIOUS"))
		followup = next(row for row in result["previous"] if row["id"].endswith("-FOLLOWUP"))
		assert len(previous["prescriptions"]) == 3
		assert all(row["auto_pex_dispensing_quantity"] == 42.5 for row in previous["prescriptions"])
		assert followup["notes"]["sr_investigations"] == "Synthetic investigation result FOLLOWUP"
		assert followup["notes"]["sr_notes"] == "Synthetic clinical update"
		assert history.get_history(current, history_limit=1)["truncated"] is True
		assert result["patient_id"] == patient.name
		assert history.normalize_history(result, frappe.get_doc("Patient Encounter", current))["current"][
			"notes"
		]["sr_notes"]

		config = frappe.get_single("Auto Pex AI Settings")
		config.enabled, config.eligible_status, config.model = 1, "Draft", "test-model"
		with (
			patch.object(workflow, "get_settings", return_value=config),
			patch.object(frappe, "enqueue") as enqueue,
		):
			name = workflow.request_draft(current)
			same_name = workflow.request_draft(current)
			assert name == same_name
			enqueue.assert_called_once()
			assert enqueue.call_args.kwargs["enqueue_after_commit"] is True
			assert enqueue.call_args.kwargs["timeout"] == workflow.GENERATION_TIMEOUT
			draft = frappe.get_doc("Auto Pex AI Draft", name)
			assert draft.status == "Queued"
			assert workflow.protects_prescription(frappe.get_doc("Patient Encounter", current))
		draft.status = "Approved"
		try:
			draft.save()
		except frappe.ValidationError:
			pass
		else:
			raise AssertionError("Direct lifecycle edit was accepted")
		assert frappe.db.get_value("Auto Pex AI Draft", name, "status") == "Queued"
		assert workflow.draft_permission(draft, user="Guest", ptype="read") is False
		assert frappe.db.get_value("Patient Encounter", current, "sr_encounter_status") == "Draft"
		same_day_checks = _check_later_same_day_followup(prefix, patient, current)
		return {
			**content_checks,
			**lab_checks,
			**report_checks,
			**same_day_checks,
			"read_only_history": "passed",
			"orders_followups_investigations_and_history_limit": "passed",
			"prescription_quantity_storage": "passed",
			"three_medication_tables": "passed",
			"cancelled_history_excluded": "passed",
			"queue_deduplication": "passed",
			"audit_fields_protected": "passed",
			"guest_access_denied": "passed",
			"real_api_calls": 0,
			"fixtures": "rolled back",
		}
	finally:
		frappe.db.rollback(save_point="auto_pex_smoke")
		frappe.clear_cache(doctype="Auto Pex AI Settings")
		frappe.set_user(original_user)


def _check_later_same_day_followup(prefix, patient, current):
	for suffix, date, kind in (
		("LATER-FOLLOWUP", "2026-02-01", "Followup"),
		("LATER-ORDER", "2026-02-01", "Order"),
		("FUTURE-FOLLOWUP", "2026-02-02", "Followup"),
	):
		frappe.get_doc(
			{
				"doctype": "Patient Encounter",
				"name": prefix + "-" + suffix,
				"patient": patient.name,
				"encounter_date": date,
				"creation": date + " 12:00:00",
				"modified": now_datetime(),
				"sr_encounter_type": kind,
				"sr_notes": "Synthetic send-only override: 2 PCS",
			}
		).db_insert()
	result = history.get_history(current)
	ids = {source["id"] for source in result["previous"]}
	assert prefix + "-LATER-FOLLOWUP" in ids
	assert prefix + "-LATER-ORDER" not in ids
	assert prefix + "-FUTURE-FOLLOWUP" not in ids
	normalized = history.normalize_history(result, frappe.get_doc("Patient Encounter", current))
	later = next(source for source in normalized["previous"] if source["id"].endswith("LATER-FOLLOWUP"))
	assert later["encounter_type"] == "Followup"
	assert later["created_at"] == "2026-02-01 12:00:00"
	return {"later_same_day_followup_included_other_future_records_excluded": "passed"}


def _check_pasted_settings(prefix):
	"""Exercise the real Singles storage and controller with rollback-only synthetic content."""
	import csv
	import io

	medicine = frappe.get_doc(
		{
			"doctype": "Medication",
			"name": prefix + "-MED",
			"medication_name": "Synthetic catalog test",
			"medication_class": "Ayurvedic Medicine",
		}
	)
	medicine.db_insert()
	if not frappe.db.exists("UOM", "PCS"):
		frappe.get_doc({"doctype": "UOM", "name": "PCS", "uom_name": "PCS"}).db_insert()
	item = frappe.get_doc(
		{"doctype": "Item", "name": prefix + "-ITEM", "item_code": prefix + "-ITEM", "stock_uom": "PCS"}
	)
	item.db_insert()
	linked = medicine.append("linked_items", {"item": item.name, "stock_uom": "PCS"})
	linked.name = prefix + "-LINK"
	linked.db_insert()
	duration = frappe.get_doc(
		{"doctype": "Prescription Duration", "name": prefix + "-PERIOD", "number": 30, "period": "Day"}
	)
	duration.db_insert()
	stream = io.StringIO(newline="")
	writer = csv.writer(stream)
	writer.writerow(["code", "medication_id", "name", "formulation"])
	formulation = 'Synthetic, "quoted"\nMultiline text ' + "x" * 140_000
	writer.writerow(["TEST", medicine.name, "Synthetic", formulation])
	config = frappe.get_single("Auto Pex AI Settings")
	config.enabled, config.auto_generate = 0, 0
	config.medicine_catalog = stream.getvalue()
	config.prescribing_constraints = "Synthetic instructions\n" + "y" * 140_000
	config.additional_medications, config.medication_rules = "", "{}"
	from auto_pex.ai.settings_policy import BASE_PROMPT_FIELDS, PROMPT_FIELDS, effective_rules

	for field in PROMPT_FIELDS:
		config.set(field, "Synthetic " + field + "\nExact second line")
	for field in BASE_PROMPT_FIELDS:
		config.set(field, "Synthetic " + field + "\nEditable base instructions")
	config.report_model = "synthetic-report-model"
	config.draft_max_output_tokens = 7000
	config.report_max_output_tokens = 15000
	config.set("quantity_defaults", [])
	config.append(
		"quantity_defaults",
		{
			"medication": medicine.name,
			"drug_code": item.name,
			"period": duration.name,
			"dispensing_quantity": 2,
			"dispensing_uom": "PCS",
		},
	)
	config.save()
	saved = frappe.get_single("Auto Pex AI Settings")
	assert saved.medicine_catalog == stream.getvalue()
	assert saved.prescribing_constraints == config.prescribing_constraints
	for field in PROMPT_FIELDS:
		assert saved.get(field) == config.get(field)
		assert saved.get(field) in provider.instructions_for(saved)
	for field in BASE_PROMPT_FIELDS:
		assert saved.get(field) == config.get(field)
	assert saved.draft_prompt in provider.instructions_for(saved)
	assert saved.report_prompt in provider.report_instructions_for(saved)
	assert saved.report_model == "synthetic-report-model"
	assert saved.draft_max_output_tokens == 7000
	assert saved.report_max_output_tokens == 15000
	saved.onload()
	assert saved.get_onload()["default_prompts"]["draft_prompt"] == provider.SYSTEM_PROMPT
	assert saved.quantity_defaults[0].dispensing_quantity == 2
	before = workflow.config_hash(saved)
	saved.quantity_defaults[0].dispensing_quantity = 3
	saved.save()
	saved = frappe.get_single("Auto Pex AI Settings")
	assert workflow.config_hash(saved) == before
	assert "dispensing_quantity" not in effective_rules(saved)[medicine.name]["repeat_dispensing"][0]
	saved.quantity_defaults[0].dispensing_uom = "Nos"
	try:
		saved.save()
	except frappe.ValidationError:
		pass
	else:
		raise AssertionError("A unit unsupported by the linked Item was saved")
	saved = frappe.get_single("Auto Pex AI Settings")
	assert pasted_catalog.parse_catalog(saved.medicine_catalog)[0]["formulation"] == formulation
	for invalid in ("medication_id,formulation\nMISSING,test", 'medication_id,formulation\nMED,"unclosed'):
		saved.medicine_catalog = invalid
		try:
			saved.save()
		except frappe.ValidationError:
			pass
		else:
			raise AssertionError("Invalid catalog was saved")
	assert frappe.get_single("Auto Pex AI Settings").medicine_catalog == stream.getvalue()
	return {
		"large_multiline_settings_save_and_parse": "passed",
		"invalid_catalog_save_rejected": "passed",
		"editable_prompts_persist_retired_count_is_ignored": "passed",
		"unsupported_default_item_unit_rejected": "passed",
	}


def _check_operational_settings():
	from auto_pex.ai.operational_policy import policy
	from auto_pex.patches.add_operational_policy import execute

	config = frappe.get_single("Auto Pex AI Settings")
	original = {
		field: config.get(field)
		for field in (
			"max_catalog_medications",
			"report_max_files",
			"generation_timeout_seconds",
			"route_encounter_place",
		)
	}
	original_mappings = [
		{"mapping_type": row.mapping_type, "value": row.value} for row in config.payment_attachment_mappings
	]
	before = workflow.config_hash(config)
	config.max_catalog_medications = 151
	config.report_max_files = 5
	config.generation_timeout_seconds = 600
	config.route_encounter_place = "OPD"
	config.set("payment_attachment_mappings", [])
	config.save()
	saved = frappe.get_single("Auto Pex AI Settings")
	assert saved.max_catalog_medications == 151 and saved.report_max_files == 5
	assert saved.route_encounter_place == "OPD" and saved.generation_timeout_seconds == 600
	assert workflow.config_hash(saved) != before
	chosen = policy(saved)
	execute()
	assert policy(frappe.get_single("Auto Pex AI Settings")) == chosen
	for field, invalid in (
		("max_catalog_medications", 1001),
		("report_max_files", 0),
		("route_encounter_place", "NONEXISTENT-PLACE"),
	):
		rejected = frappe.get_single("Auto Pex AI Settings")
		rejected.set(field, invalid)
		try:
			rejected.save()
		except frappe.ValidationError:
			pass
		else:
			raise AssertionError(f"Invalid operational setting accepted: {field}")
	assert policy(frappe.get_single("Auto Pex AI Settings")) == chosen
	config = frappe.get_single("Auto Pex AI Settings")
	config.update(original)
	config.set("payment_attachment_mappings", original_mappings)
	config.save()
	return {
		"operational_settings_persist_and_invalidate_drafts": "passed",
		"invalid_operational_settings_rejected": "passed",
		"migration_preserves_saved_choices_and_empty_payment_table": "passed",
	}


def _check_laboratory_history(prefix, patient, current):
	"""Real permission-filtered queries and child-result snapshots, all rolled back by run()."""
	other = frappe.get_doc(
		{"doctype": "Patient", "name": prefix + "-OTHER", "first_name": "Other synthetic patient"}
	)
	other.db_insert()
	for suffix, overrides in (
		("LAB", {}),
		("UNDATED-RESULT", {"result_date": None, "date": "2026-01-11"}),
		("CREATION-DATE", {"result_date": None, "date": None}),
		("FUTURE", {"result_date": "2026-03-01"}),
		("OLD", {"result_date": "2020-01-01"}),
		("CANCELLED-LAB", {"docstatus": 2}),
		("REJECTED-LAB", {"status": "Rejected"}),
		("OTHER-LAB", {"patient": other.name}),
	):
		lab = frappe.get_doc(
			{
				"doctype": "Lab Test",
				"name": prefix + "-" + suffix,
				"patient": patient.name,
				"date": "2026-01-10",
				"result_date": "2026-01-20",
				"creation": "2026-01-10 09:00:00",
				"modified": "2026-01-20 09:00:00",
				"docstatus": 1,
				"status": "Approved",
				"lab_test_name": "Synthetic panel",
				**overrides,
			}
		)
		lab.db_insert()
		if suffix == "LAB":
			for table, values in (
				(
					"normal_test_items",
					{
						"lab_test_event": "Synthetic analyte",
						"result_value": "7.2",
						"lab_test_uom": "unit",
						"normal_range": "Synthetic reference",
					},
				),
				(
					"descriptive_test_items",
					{
						"lab_test_particulars": "Synthetic description",
						"result_value": "Synthetic text result",
					},
				),
				(
					"organism_test_items",
					{
						"organism": "Synthetic organism",
						"colony_population": "Synthetic count",
						"colony_uom": "unit",
					},
				),
				(
					"sensitivity_test_items",
					{"antibiotic": "Synthetic antibiotic", "antibiotic_sensitivity": "Synthetic finding"},
				),
			):
				child = lab.append(table, values)
				child.db_insert()
				if table == "normal_test_items":
					result_row = child.name
	for suffix, overrides in (
		("OBS", {}),
		("COMPONENT", {"parent_observation": prefix + "-OBS"}),
		("OTHER-OBS", {"patient": other.name}),
		("FUTURE-OBS", {"time_of_result": "2026-03-01 09:00:00"}),
		("NON-LAB-OBS", {"observation_category": "Vital Signs"}),
		("ERROR-OBS", {"status": "Entered in Error"}),
	):
		frappe.get_doc(
			{
				"doctype": "Observation",
				"name": prefix + "-" + suffix,
				"patient": patient.name,
				"observation_category": "Laboratory",
				"status": "Final",
				"docstatus": 1,
				"time_of_result": "2026-01-25 09:00:00",
				"posting_date": "2026-01-10",
				"creation": "2026-01-10 09:00:00",
				"modified": "2026-01-25 09:00:00",
				"permitted_data_type": "Numeric",
				"result_data": "0",
				"result_float": 0,
				"permitted_unit": "unit",
				"reference": "Synthetic reference",
				"result_interpretation": "Synthetic interpretation",
				**overrides,
			}
		).db_insert()
	doc = frappe.get_doc("Patient Encounter", current)
	raw = history.get_history(current)
	clinical = history.normalize_history(raw, doc, 365, 20)
	assert {row["name"] for row in clinical["investigations"]} == {
		prefix + "-" + suffix for suffix in ("LAB", "UNDATED-RESULT", "CREATION-DATE", "OBS", "COMPONENT")
	}
	lab = next(row for row in clinical["investigations"] if row["name"] == prefix + "-LAB")
	for table in (
		"normal_test_items",
		"descriptive_test_items",
		"organism_test_items",
		"sensitivity_test_items",
	):
		assert len(lab["details"][table]) == 1
	assert lab["details"]["normal_test_items"][0]["result_value"] == "7.2"
	assert lab["details"]["normal_test_items"][0]["normal_range"] == "Synthetic reference"
	assert history.get_history(current, history_limit=1)["investigations_truncated"] is True
	before = workflow.context_hash(clinical, {})
	# A child-only result correction must be detected even when the parent timestamp stays unchanged.
	frappe.db.set_value("Normal Test Result", result_row, "result_value", "8.4")
	after = history.normalize_history(history.get_history(current), doc, 365, 20)
	assert workflow.context_hash(after, {}) != before
	return {
		"lab_results_and_observation_components": "passed",
		"lab_patient_and_date_isolation": "passed",
		"lab_count_truncation": "passed",
		"lab_child_result_freshness": "passed",
	}


def _check_attached_reports(prefix, current):
	import json
	from pathlib import Path
	from tempfile import TemporaryDirectory

	from auto_pex.ai import provider, reports
	from auto_pex.ai.test_reports import extraction, pdf

	frappe.db.savepoint("auto_pex_reports")
	try:
		with TemporaryDirectory(
			prefix="auto-pex-test-", dir=frappe.get_site_path("private", "files")
		) as folder:
			root = Path(folder)
			for suffix, parent in (
				("CURRENT", current),
				("PREVIOUS", prefix + "-PREVIOUS"),
				("OTHER", prefix + "-OTHER-ENCOUNTER"),
			):
				path = root / (suffix + ".pdf")
				path.write_bytes(pdf())
				frappe.get_doc(
					{
						"doctype": "File",
						"name": prefix + "-FILE-" + suffix,
						"file_name": path.name,
						"file_url": "/private/files/" + root.name + "/" + path.name,
						"is_private": 1,
						"is_folder": 0,
						"attached_to_doctype": "Patient Encounter",
						"attached_to_name": parent,
					}
				).db_insert()
			# Synthetic versions of missing/mislinked historical payment proofs and a
			# sidebar proof with no clinical reference. None has readable report bytes.
			payment_type = frappe.get_meta("Patient Encounter").get_field("enc_multi_payments").options
			for index, suffix in enumerate(("MISSING", "MISLINKED"), start=1):
				frappe.get_doc(
					{
						"doctype": payment_type,
						"name": prefix + "-PAYMENT-" + suffix,
						"parent": prefix + "-PREVIOUS",
						"parenttype": "Patient Encounter",
						"parentfield": "enc_multi_payments",
						"idx": index,
						"mmp_payment_proof": "/private/files/" + prefix + "-" + suffix + ".pdf",
					}
				).db_insert()
			for suffix, parent in (("MISLINKED", "new-patient-encounter-test"), ("SIDEBAR", current)):
				frappe.get_doc(
					{
						"doctype": "File",
						"name": prefix + "-FILE-" + suffix,
						"file_name": suffix + ".pdf",
						"file_url": "/private/files/" + prefix + "-" + suffix + ".pdf",
						"is_private": 1,
						"is_folder": 0,
						"attached_to_doctype": "Patient Encounter",
						"attached_to_name": parent,
						"attached_to_field": "mmp_payment_proof",
					}
				).db_insert()
			doc = frappe.get_doc("Patient Encounter", current)
			config = frappe.get_single("Auto Pex AI Settings")
			config.history_source = "Local read-only API"
			config.model = "synthetic-model"
			clinical = history.fetch_history(doc, config)
			assert len(clinical["attached_reports"]) == 2
			before = workflow.context_hash(clinical, {})
			snapshots = []
			with patch.object(
				provider, "extract_report", return_value=(extraction(), "SYNTHETIC", {})
			) as reader:
				reports.extract(clinical, config, lambda: snapshots.append(json.dumps(clinical)))
			assert reader.call_count == 2
			assert len(snapshots) == 2
			reports.require_complete(clinical)
			assert workflow.context_hash(clinical, {}) == before
			assert any(source.startswith("File:") for source in history.source_ids(clinical))
			# Change only bytes on disk, without touching File.modified or content_hash.
			(root / "CURRENT.pdf").write_bytes(pdf(1))
			fresh = history.fetch_history(doc, config)
			assert workflow.context_hash(fresh, {}) != before
			config.history_source = "Remote read-only API"
			assert len(reports.manifest(doc, clinical, local_history=False)) == 1
		return {
			"payment_proofs_excluded_clinical_reports_preserved": "passed",
			"encounter_report_files_and_patient_scope": "passed",
			"report_extraction_audit": "passed",
			"report_file_bytes_freshness": "passed",
			"remote_history_current_local_reports": "passed",
		}
	finally:
		frappe.db.rollback(save_point="auto_pex_reports")
