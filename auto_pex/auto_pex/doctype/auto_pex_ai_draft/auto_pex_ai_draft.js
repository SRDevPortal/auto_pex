frappe.ui.form.on("Auto Pex AI Draft", {
	refresh(frm) {
		const editable =
			["Ready", "Needs Review"].includes(frm.doc.status) &&
			frappe.user.has_role("Auto Pex AI Reviewer");
		["items", "instruction", "review_notes", "concerns_resolved"].forEach((field) =>
			frm.set_df_property(field, "read_only", !editable)
		);
		frm.set_intro(
			__(
				"AI proposal only. Review the clinical history and every medication before approval."
			)
		);
		render_comparison(frm);
		const act = async (method) => {
			if (frm.is_dirty()) await frm.save();
			const result = await frappe.call({
				method: `auto_pex.ai.workflow.${method}`,
				args: { name: frm.doc.name, modified: frm.doc.modified },
				freeze: true,
				freeze_message: __("Checking the current clinical records"),
			});
			if (result.message?.message) frappe.msgprint(result.message.message);
			await frm.reload_doc();
		};
		if (editable) {
			frm.add_custom_button(__("Approve and Apply"), () => {
				frappe.confirm(
					__(
						"Apply this reviewed prescription and change the encounter to its configured approved status?"
					),
					() => act("approve_draft")
				);
			});
			frm.add_custom_button(__("Reject"), () => act("reject_draft"));
		}
		if (
			["Ready", "Needs Review", "Failed", "Stale", "Rejected"].includes(frm.doc.status) &&
			frappe.user.has_role("Auto Pex AI Reviewer")
		) {
			frm.add_custom_button(__("Regenerate"), async () => {
				if (frm.is_dirty()) await frm.save();
				const result = await frappe.call({
					method: "auto_pex.ai.workflow.request_draft",
					args: { encounter: frm.doc.encounter, regenerate: 1 },
					freeze: true,
				});
				if (result.message) frappe.set_route("Form", "Auto Pex AI Draft", result.message);
			});
		}
		frm.add_custom_button(__("Open Encounter"), () =>
			frappe.set_route("Form", "Patient Encounter", frm.doc.encounter)
		);
		frm.add_custom_button(__("Refresh Status"), () => frm.reload_doc());
	},
});

frappe.ui.form.on("Auto Pex AI Prescription Item", Object.fromEntries(
	["medication", "medication_class", "dosage", "period", "dosage_form", "dispensing_quantity", "dispensing_uom", "instruction", "source_ids", "items_add", "items_remove"]
		.map(field => [field, frm => render_comparison(frm)])
));

function render_comparison(frm) {
	frm.fields_dict.review_html.$wrapper.html(build_clinical_review(frm.doc));
}

function build_clinical_review(doc) {
	const escape = value => frappe.utils.escape_html(String(value ?? ""));
	const parse = (text, fallback = {}) => {
		try { return JSON.parse(text || "null") ?? fallback; } catch { return fallback; }
	};
	const context = parse(doc.context_json);
	const records = Array.isArray(context.previous) ? context.previous.slice().sort((a, b) => String(b.date).localeCompare(String(a.date)) || String(b.created_at || "").localeCompare(String(a.created_at || ""))) : [];
	const current = context.current || {};
	const sources = new Map([current, ...records].filter(r => r.id).map(r => [r.id, r]));
	const link = id => sources.has(id)
		? `<a href="/app/patient-encounter/${encodeURIComponent(id)}" target="_blank" rel="noopener noreferrer">${escape(id)}</a>`
		: `<span class="text-danger">Unavailable source: ${escape(id)}</span>`;
	const instructions = row => row.instruction || row.comment || row.sr_drug_instruction || "";
	const quantity = row => {
		const value = row.dispensing_quantity ?? row.auto_pex_dispensing_quantity;
		const unit = row.dispensing_uom ?? row.auto_pex_dispensing_uom;
		return Number(value) > 0 && unit ? `${value} ${unit}` : "Not recorded";
	};
	const table = rows => `<div class="table-responsive"><table class="table table-bordered">
		<thead><tr><th>Medicine</th><th>Dose / frequency</th><th>Duration</th><th>Quantity to dispense</th><th>Directions</th></tr></thead>
		<tbody>${rows.map(row => `<tr><td>${escape(row.medication)}<br><small>${escape(row.medication_class)}</small></td>
		<td>${escape(row.dosage || "Not recorded")}<br><small>${escape(row.dosage_form || "")}</small></td>
		<td>${escape(row.period || "Not recorded")}</td><td>${escape(quantity(row))}</td><td>${escape(instructions(row))}</td></tr>`).join("")}</tbody></table></div>`;
	// Escape first, then highlight exact phrases without rewriting the recorded note.
	const noteText = value => escape(value).replace(/\b(send\s+only|do\s+not\s+send|don&#39;t\s+send|exclude|top\s*up|\d+(?:\.\d+)?\s*(?:PCS|Nos|bottles?|pieces?|packs?))\b/gi, '<mark>$1</mark>');
	const noteFields = {sr_notes: "Order / followup note", sr_complaints: "Complaints", sr_observations: "Observations", sr_investigations: "Investigations", sr_diagnosis: "Diagnosis"};
	const notes = record => {
		const fields = Object.entries(noteFields).filter(([key]) => record.notes?.[key]).map(([key, label]) => [label, record.notes[key]]);
		if (record.instruction) fields.push(["Encounter instructions", record.instruction]);
		return fields.map(([label, value]) => `<p><strong>${escape(label)}</strong></p><div style="white-space:pre-wrap">${noteText(value)}</div>`).join("") || "<p>No notes recorded.</p>";
	};
	const header = record => `<p><strong>${escape(record.date || "Date not recorded")}</strong> · ${link(record.id)}${record.encounter_type ? ` · ${escape(record.encounter_type)}` : ""}${record.created_at ? ` · Recorded ${escape(record.created_at)}` : ""}</p>`;
	const validation = context.proposal_validation || {};
	const issues = validation.issues?.length ? validation.issues : context.failure?.issues || [];
	const submitted = records.filter(r => r.docstatus === 1 && r.prescriptions?.length);
	const newest = submitted[0];
	const tied = newest && submitted.filter(r => r.date === newest.date).length > 1;
	const savedBaseline = sources.get(validation.repeat_baseline?.source_id);
	const baseline = savedBaseline?.docstatus === 1 && savedBaseline.prescriptions?.length ? savedBaseline : tied ? null : newest;
	const sameDay = records.filter(r => r.date === current.date && (r.instruction || Object.values(r.notes || {}).some(Boolean)));
	const later = baseline ? records.filter(r => r.id !== baseline.id && r.date >= baseline.date && !r.prescriptions?.length) : [];
	const currentBlock = `<h5>Current order instructions</h5>${header(current)}${notes(current)}${sameDay.length
		? `<h6>Same-day followup / encounter notes supplied to the AI</h6>${sameDay.map(r => header(r) + notes(r)).join("")}`
		: '<p class="text-muted">No same-day followup instructions were supplied in this snapshot.</p>'}`;
	const baselineBlock = `<h5>Last submitted prescription</h5>${baseline ? `${header(baseline)}${table(baseline.prescriptions)}`
		: `<p>${tied ? "Multiple submitted prescriptions share the latest date. Confirm the intended prescription; no comparison baseline has been assumed." : "No submitted prescription with medication rows was supplied."}</p>`}
		${later.length ? `<h6>Later followups / contact notes — no prescription rows</h6>${later.filter(r => !sameDay.includes(r)).map(r => `<details><summary>${escape(r.date)} · ${escape(r.id)} · No prescription rows</summary>${header(r)}${notes(r)}</details>`).join("")}` : ""}`;
	const accepted = Array.isArray(doc.items) ? doc.items : [];
	const raw = parse(doc.original_response);
	const rejected = doc.status === "Failed" && !accepted.length;
	const proposalRows = accepted.length ? accepted : rejected ? (validation.proposal?.items || raw.items || []) : [];
	const proposed = Array.isArray(proposalRows) ? proposalRows.filter(row => row && typeof row === "object") : [];
	const key = row => `${row.medication_class || ""}\u0000${row.medication || ""}`;
	const previousRows = new Map((baseline?.prescriptions || []).map(row => [key(row), row]));
	const proposedRows = new Map(proposed.map(row => [key(row), row]));
	const cited = row => {
		const refs = Array.isArray(row.source_ids) ? row.source_ids : parse(row.source_ids, []);
		return Array.isArray(refs) && refs.length ? refs.map(link).join(", ") : "No supporting source cited";
	};
	const changes = [];
	if (baseline && proposed.length) {
		for (const row of proposed) {
			const old = previousRows.get(key(row));
			if (!old) changes.push({name: row.medication, kind: "Added", detail: `Proposed quantity: ${escape(quantity(row))}`, evidence: cited(row)});
			else {
				const differences = [];
				for (const [field, label] of [["dosage", "Dose / frequency"], ["period", "Duration"], ["dosage_form", "Form"]]) {
					if ((old[field] || "") !== (row[field] || "")) differences.push(`${label}: ${escape(old[field] || "Not recorded")} → ${escape(row[field] || "Not recorded")}`);
				}
				if (quantity(old) !== quantity(row)) differences.push(`Quantity: ${escape(quantity(old))} → ${escape(quantity(row))}`);
				if (instructions(old).trim() !== instructions(row).trim()) differences.push(`Directions: ${escape(instructions(old) || "Not recorded")} → ${escape(instructions(row) || "Not recorded")}`);
				if (differences.length) changes.push({name: row.medication, kind: "Changed", detail: differences.join("<br>"), evidence: `${link(baseline.id)}; ${cited(row)}`});
			}
		}
		for (const [id, old] of previousRows) if (!proposedRows.has(id)) changes.push({name: old.medication, kind: "Removed from proposal", detail: "Compare with the current instructions; a removal is not automatically justified.", evidence: `${link(baseline.id)}; current instructions: ${link(current.id)}`});
	}
	const changesBlock = `<h5>Changes in this draft${rejected ? " — rejected AI suggestion" : ""}</h5>${rejected ? '<p>This comparison describes rejected suggestions. These are not accepted reviewer rows and cannot be approved.</p>' : ""}
		${!baseline ? '<p>A confirmed comparison prescription is required.</p>' : !proposed.length ? '<p>No proposed rows are available to compare.</p>' : !changes.length ? '<p>No medicine, dosage, form, duration, direction or dispensing-quantity changes detected against the displayed prescription.</p>'
		: `<div class="table-responsive"><table class="table table-bordered"><thead><tr><th>Medicine</th><th>Change</th><th>Before → proposed</th><th>Cited sources — verify support</th></tr></thead><tbody>${changes.map(change => `<tr><td>${escape(change.name)}</td><td>${escape(change.kind)}</td><td>${change.detail}</td><td>${change.evidence}</td></tr>`).join("")}</tbody></table></div>`}
		${doc.summary ? `<details><summary>AI-written summary${rejected ? " (rejected suggestion)" : ""}</summary><p style="white-space:pre-wrap">${escape(doc.summary)}</p></details>` : ""}`;
	const older = records.filter(r => r.id !== baseline?.id && !later.includes(r) && !sameDay.includes(r));
	const reportDate = report => report.date || [...new Set((report.references || []).map(ref => sources.get(ref.encounter)?.date).filter(Boolean))].sort().join(", ");
	const historyBlock = `<details><summary>Earlier history and reports</summary>${older.map(r => `<details><summary>${escape(r.date)} · ${escape(r.id)} · ${r.prescriptions?.length ? (r.docstatus === 1 ? "Submitted prescription" : "Unsubmitted prescription") : "Contact notes — no prescription rows"}</summary>${header(r)}${notes(r)}${r.prescriptions?.length ? table(r.prescriptions) : ""}</details>`).join("") || '<p>No older encounters supplied.</p>'}
		${(context.attached_reports || []).slice().sort((a, b) => reportDate(b).localeCompare(reportDate(a))).map(report => {
			const extraction = (context.report_extractions || []).find(value => value.id === report.id);
			const pages = extraction?.result?.pages;
			const complete = Array.isArray(pages) && pages.length > 0 && pages.length === report.pages && pages.every(page => page.readable === true);
			const state = complete ? "Read by AI — verify against original" : Array.isArray(pages) ? "Partially read / unreadable" : "Not read by AI";
			const dateLabel = report.date || (reportDate(report) ? `Encounter date: ${reportDate(report)}` : "Date not supplied");
			return `<details><summary>${escape(dateLabel)} · ${escape(report.filename)} · ${state}</summary><p>${(report.references || []).map(ref => link(ref.encounter)).join(", ")}</p>${Array.isArray(pages) ? pages.map(page => `<p>Page ${escape(page.page)} — ${page.readable ? "Read" : "Unreadable / incomplete"}</p><pre style="white-space:pre-wrap">${escape(page.text)}</pre><p>${escape((page.uncertainties || []).join("; "))}</p>`).join("") : '<p>No extracted report text is available.</p>'}</details>`;
		}).join("")}
		${(context.investigations || []).map(source => `<details><summary>${escape(source.date)} · ${escape(source.id)} · ${escape(source.status)}</summary>${Object.entries(source.details || {}).map(([label, value]) => `<p><strong>${escape(label.replaceAll("_", " "))}</strong>: ${escape(typeof value === "object" ? JSON.stringify(value) : value)}</p>`).join("")}</details>`).join("")}
		<details><summary>Patient background supplied to the AI</summary>${Object.entries(context.patient_history || {}).filter(([name]) => !["id", "modified"].includes(name)).map(([name, value]) => `<p><strong>${escape(name.replaceAll("_", " "))}</strong>: ${escape(value || "Not documented")}</p>`).join("")}</details></details>`;
	const rawRows = validation.proposal?.items || raw.items || [];
	const findingRows = issues.map(issue => {
		const medicine = issue.medication || rawRows[issue.row - 1]?.medication;
		const location = issue.row ? `Row ${escape(issue.row)}${medicine ? ` (${escape(medicine)})` : ""}` : "Proposal";
		return `<li>${location} — ${escape(issue.field)}: ${escape(issue.reason)}.${issue.medication ? ` Medication: ${escape(issue.medication)}.` : ""}${issue.source_id ? ` Source: ${link(issue.source_id)}.` : ""}${issue.expected_value != null ? ` Expected: ${escape(issue.expected_value)}.` : ""}${issue.allowed_values?.length ? ` Allowed: ${escape(issue.allowed_values.join(", "))}.` : ""}</li>`;
	}).join("");
	const missingRef = issues.find(issue => issue.field === "source_ids" && /missing or unknown source/.test(issue.reason));
	const failedRow = missingRef && rawRows[missingRef.row - 1];
	const failure = failedRow ? `Row ${missingRef.row} (${failedRow.medication}) cited an encounter that was missing from the supplied history.` : doc.failure_reason || "See the validation findings below.";
	const findings = !accepted.length ? `<div class="alert ${doc.status === "Failed" ? "alert-danger" : "alert-info"}" role="status"><strong>No prescription is available for review.</strong><p>${escape(doc.status === "Failed" ? failure : "No accepted prescription rows are available to approve.")}</p>${doc.status === "Failed" ? '<p>The saved raw response is a rejected suggestion, not an accepted prescription. No medication rows were applied.</p>' : ""}</div>` : "";
	return `<section aria-label="Clinical History Used"><h4>Clinical History Used</h4>${context.truncated ? '<p class="text-warning">The supplied history was limited. Check completeness before approving.</p>' : ""}${currentBlock}${baselineBlock}${changesBlock}${historyBlock}</section>
		<h4>Proposed prescription</h4>${findings}${issues.length ? `<h5>Validation findings</h5><ul>${findingRows}</ul>` : ""}`;
}
