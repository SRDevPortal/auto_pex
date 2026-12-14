frappe.ui.form.on("Auto Pex AI Draft", {
	async refresh(frm) {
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
		frm.__auto_pex_review = null;
		frm.fields_dict.review_html.$wrapper.text(
			__("Loading the order and comparison prescription…")
		);
		if (!(await load_review(frm, false))) return;
		frm.add_custom_button(__("Load full history and reports"), () => load_review(frm, true));
		frm.add_custom_button(__("View audit details"), () => show_audit_details(frm));
		frm.add_custom_button(__("View audit events"), () => show_audit_events(frm));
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

frappe.ui.form.on(
	"Auto Pex AI Prescription Item",
	Object.fromEntries(
		[
			"medication",
			"medication_class",
			"dosage",
			"period",
			"dosage_form",
			"dispensing_uom",
			"instruction",
			"source_ids",
			"items_add",
			"items_remove",
		].map((field) => [field, (frm) => render_comparison(frm)])
	)
);

function render_comparison(frm) {
	if (!frm.__auto_pex_review || frm.__auto_pex_review.modified !== frm.doc.modified) return;
	frm.fields_dict.review_html.$wrapper.html(
		build_clinical_review({ ...frm.doc, ...frm.__auto_pex_review })
	);
}

async function load_review(frm, full) {
	const name = frm.doc.name;
	const modified = frm.doc.modified;
	const request = (frm.__auto_pex_review_request || 0) + 1;
	frm.__auto_pex_review_request = request;
	try {
		const result = await frappe.call({
			method: "auto_pex.ai.audit_storage.get_review",
			args: { name, full_history: full ? 1 : 0 },
			type: "GET",
		});
		if (
			frm.doc.name !== name ||
			frm.doc.modified !== modified ||
			frm.__auto_pex_review_request !== request
		)
			return false;
		if (result.message?.modified !== modified) {
			frm.fields_dict.review_html.$wrapper.text(
				__("This draft changed. Reload it before reviewing.")
			);
			return false;
		}
		// Keep evidence outside frm.doc so normal saves never send it back to the server.
		frm.__auto_pex_review = result.message;
		render_comparison(frm);
		return true;
	} catch (error) {
		if (frm.doc.name === name && frm.__auto_pex_review_request === request) {
			frm.fields_dict.review_html.$wrapper.text(
				__(
					"Review evidence could not be loaded. Check access and reload before approving."
				)
			);
		}
		return false;
	}
}

async function show_audit_details(frm, version = null) {
	const labels = {
		"Clinical history": "context_json",
		"Medication catalog": "catalog_json",
		"Configuration and prompts": "configuration_json",
		"Encounter input": "input_snapshot",
		"Original AI response": "original_response",
		"Token usage": "usage_json",
	};
	const name = frm.doc.name;
	const dialog = new frappe.ui.Dialog({
		title: __(version ? "Historical audit event" : "Audit evidence"),
		fields: [
			{
				fieldname: "evidence",
				fieldtype: "Select",
				label: __("Evidence"),
				options: [...(version ? ["Event details"] : []), ...Object.keys(labels)].join(
					"\n"
				),
				default: version ? "Event details" : "Original AI response",
			},
			{ fieldname: "output", fieldtype: "HTML" },
		],
		primary_action_label: __("Load evidence"),
		primary_action: async () => {
			const result = await frappe.call({
				method: "auto_pex.ai.audit_storage.get_detail",
				args: {
					name,
					...(version ? { version } : {}),
					...(labels[dialog.get_value("evidence")]
						? { field: labels[dialog.get_value("evidence")] }
						: {}),
				},
				type: "GET",
			});
			dialog.fields_dict.output.$wrapper.empty().append(
				$("<pre>")
					.css({ "white-space": "pre-wrap", "max-height": "60vh", overflow: "auto" })
					.text(result.message?.text || __("No evidence recorded."))
			);
		},
	});
	dialog.show();
}

function show_audit_events(frm) {
	let start = 0;
	const name = frm.doc.name;
	const dialog = new frappe.ui.Dialog({
		title: __("Audit events"),
		fields: [{ fieldname: "events", fieldtype: "HTML" }],
		primary_action_label: __("Load next 20"),
		primary_action: async () => {
			const result = await frappe.call({
				method: "auto_pex.ai.audit_storage.get_events",
				args: { name, start },
				type: "GET",
			});
			const rows = result.message || [];
			for (const row of rows) {
				$("<button type='button' class='btn btn-default btn-sm'>")
					.text(`${row.creation} — ${row.owner}`)
					.on("click", () => show_audit_details({ doc: { name } }, row.name))
					.appendTo(dialog.fields_dict.events.$wrapper);
			}
			start += rows.length;
			if (rows.length < 20) dialog.get_primary_btn().prop("disabled", true);
		},
	});
	dialog.show();
	dialog.get_primary_btn().trigger("click");
}

function build_clinical_review(doc) {
	const escape = (value) => frappe.utils.escape_html(String(value ?? ""));
	const parse = (text, fallback = {}) => {
		try {
			return JSON.parse(text || "null") ?? fallback;
		} catch {
			return fallback;
		}
	};
	const context = parse(doc.context_json);
	const policy = parse(doc.catalog_json).prescription_policy ||
		parse(doc.configuration_json).prescription_policy || {
			dispensing_optional: true,
			form_rules: [],
		};
	const formRules = new Map(
		(policy.form_rules || []).map((rule) => [
			String(rule.dosage_form).trim().toLowerCase(),
			rule,
		])
	);
	const records = Array.isArray(context.previous)
		? context.previous
				.slice()
				.sort(
					(a, b) =>
						String(b.date).localeCompare(String(a.date)) ||
						String(b.created_at || "").localeCompare(String(a.created_at || ""))
				)
		: [];
	const current = context.current || {};
	const sources = new Map([current, ...records].filter((r) => r.id).map((r) => [r.id, r]));
	const link = (id) =>
		sources.has(id)
			? `<a href="/app/patient-encounter/${encodeURIComponent(
					id
			  )}" target="_blank" rel="noopener noreferrer">${escape(id)}</a>`
			: `<span class="text-danger">Unavailable source: ${escape(id)}</span>`;
	const instructions = (row) => row.instruction || row.comment || row.sr_drug_instruction || "";
	const unit = (row) => row.dispensing_uom ?? row.auto_pex_dispensing_uom ?? "";
	const dosageMeaning = (row) => {
		const rule = formRules.get(
			String(row.dosage_form || "")
				.trim()
				.toLowerCase()
		);
		return rule?.dosage_meaning === "Planned Packs"
			? "Planned packs; directions below"
			: rule
			? `Administration schedule; ${rule.default_packs} planned pack(s)${
					rule.allow_order_override ? " by default" : ""
			  }`
			: row.dosage_form || "";
	};
	const table = (rows) => `<div class="table-responsive"><table class="table table-bordered">
		<thead><tr><th>Medicine</th><th>Dosage</th><th>Duration</th><th>Dispensing Unit (${
			policy.dispensing_optional ? "optional" : "required"
		})</th><th>Directions</th></tr></thead>
		<tbody>${rows
			.map(
				(row) => `<tr><td>${escape(row.medication)}<br><small>${escape(
					row.medication_class
				)}</small></td>
		<td>${escape(row.dosage || "Not recorded")}<br><small>${escape(dosageMeaning(row))}</small></td>
		<td>${escape(row.period || "Not recorded")}</td><td>${escape(
					unit(row) || (policy.dispensing_optional ? "Optional" : "Required by settings")
				)}</td><td>${escape(instructions(row))}</td></tr>`
			)
			.join("")}</tbody></table></div>`;
	// Escape first, then highlight exact phrases without rewriting the recorded note.
	const noteText = (value) =>
		escape(value).replace(
			/\b(send\s+only|do\s+not\s+send|don&#39;t\s+send|exclude|top\s*up|\d+(?:\.\d+)?\s*(?:PCS|Nos|bottles?|pieces?|packs?))\b/gi,
			"<mark>$1</mark>"
		);
	const noteFields = {
		sr_notes: "Order / followup note",
		sr_complaints: "Complaints",
		sr_observations: "Observations",
		sr_investigations: "Investigations",
		sr_diagnosis: "Diagnosis",
	};
	const notes = (record) => {
		const fields = Object.entries(noteFields)
			.filter(([key]) => record.notes?.[key])
			.map(([key, label]) => [label, record.notes[key]]);
		if (record.instruction) fields.push(["Encounter instructions", record.instruction]);
		return (
			fields
				.map(
					([label, value]) =>
						`<p><strong>${escape(
							label
						)}</strong></p><div style="white-space:pre-wrap">${noteText(value)}</div>`
				)
				.join("") || "<p>No notes recorded.</p>"
		);
	};
	const header = (record) =>
		`<p><strong>${escape(record.date || "Date not recorded")}</strong> · ${link(record.id)}${
			record.encounter_type ? ` · ${escape(record.encounter_type)}` : ""
		}${record.created_at ? ` · Recorded ${escape(record.created_at)}` : ""}</p>`;
	const validation = context.proposal_validation || {};
	const adjustments = (validation.adjustments || [])
		.map((change) => {
			if (change.field === "items")
				return `<li>Excluded ${escape(
					change.medication
				)} under the current only order.</li>`;
			if (change.field === "dosage")
				return `<li>Row ${escape(change.row)}: planned packs set to ${escape(
					change.expected_value
				)}.</li>`;
			if (change.field === "drug_code")
				return `<li>Row ${escape(change.row)}: verified linked Item ${escape(
					change.expected_value || "from the permitted catalog"
				)}.</li>`;
			if (change.source === "review text reconciled with medicine rows")
				return `<li>Review text corrected: ${escape(
					change.reason
				)}. Medicine-specific directions are unchanged.</li>`;
			return "";
		})
		.join("");
	const issues = validation.issues?.length ? validation.issues : context.failure?.issues || [];
	const submitted = records.filter(
		(r) => r.docstatus === 1 && (r.has_prescription || r.prescriptions?.length)
	);
	const newest = submitted[0];
	const tied = newest && submitted.filter((r) => r.date === newest.date).length > 1;
	const savedBaseline = sources.get(validation.repeat_baseline?.source_id);
	const unresolvedRepeat = validation.repeat_baseline?.issues?.length;
	const baseline = unresolvedRepeat
		? null
		: savedBaseline?.docstatus === 1 && savedBaseline.prescriptions?.length
		? savedBaseline
		: tied
		? null
		: newest;
	const sameDay = records.filter(
		(r) =>
			r.date === current.date &&
			(r.instruction || Object.values(r.notes || {}).some(Boolean))
	);
	const later = baseline
		? records.filter(
				(r) =>
					r.id !== baseline.id &&
					r.date >= baseline.date &&
					!(r.has_prescription || r.prescriptions?.length)
		  )
		: [];
	const currentBlock = `<h5>Current order instructions</h5>${header(current)}${notes(current)}${
		sameDay.length
			? `<h6>Same-day followup / encounter notes supplied to the AI</h6>${sameDay
					.map((r) => header(r) + notes(r))
					.join("")}`
			: '<p class="text-muted">No same-day followup instructions were supplied in this snapshot.</p>'
	}`;
	const baselineBlock = `<h5>${
		unresolvedRepeat
			? "Choose repeat prescription"
			: savedBaseline
			? "Selected submitted prescription"
			: "Last submitted prescription"
	}</h5>${
		baseline
			? `${header(baseline)}${table(baseline.prescriptions)}`
			: unresolvedRepeat
			? `<p>Select the intended submitted prescription. In the current encounter instructions, enter <strong>Repeat prescription &lt;encounter ID&gt;</strong>, then regenerate.</p><ul>${submitted
					.map((r) => `<li>${escape(r.date)}: ${link(r.id)}</li>`)
					.join("")}</ul>`
			: `<p>${
					tied
						? "Multiple submitted prescriptions share the latest date. Confirm the intended prescription; no comparison baseline has been assumed."
						: "No submitted prescription with medication rows was supplied."
			  }</p>`
	}
		${
			later.length
				? `<h6>Later followups / contact notes — no prescription rows</h6>${later
						.filter((r) => !sameDay.includes(r))
						.map(
							(r) =>
								`<details><summary>${escape(r.date)} · ${escape(
									r.id
								)} · No prescription rows</summary>${header(r)}${notes(
									r
								)}</details>`
						)
						.join("")}`
				: ""
		}`;
	const accepted = Array.isArray(doc.items) ? doc.items : [];
	const raw = parse(doc.original_response);
	const rejected = doc.status === "Failed" && !accepted.length;
	const proposalRows = accepted.length
		? accepted
		: rejected
		? validation.proposal?.items || raw.items || []
		: [];
	const proposed = Array.isArray(proposalRows)
		? proposalRows.filter((row) => row && typeof row === "object")
		: [];
	const key = (row) => `${row.medication_class || ""}\u0000${row.medication || ""}`;
	const previousRows = new Map((baseline?.prescriptions || []).map((row) => [key(row), row]));
	const proposedRows = new Map(proposed.map((row) => [key(row), row]));
	const cited = (row) => {
		const refs = Array.isArray(row.source_ids) ? row.source_ids : parse(row.source_ids, []);
		return Array.isArray(refs) && refs.length
			? refs.map(link).join(", ")
			: "No supporting source cited";
	};
	const changes = [];
	if (baseline && proposed.length) {
		for (const row of proposed) {
			const old = previousRows.get(key(row));
			if (!old)
				changes.push({
					name: row.medication,
					kind: "Added",
					detail: `Dispensing Unit: ${escape(
						unit(row) ||
							(policy.dispensing_optional ? "Optional" : "Required by settings")
					)}`,
					evidence: cited(row),
				});
			else {
				const differences = [];
				for (const [field, label] of [
					["dosage", "Dose / frequency"],
					["period", "Duration"],
					["dosage_form", "Form"],
				]) {
					if ((old[field] || "") !== (row[field] || ""))
						differences.push(
							`${label}: ${escape(old[field] || "Not recorded")} → ${escape(
								row[field] || "Not recorded"
							)}`
						);
				}
				if (unit(old) !== unit(row))
					differences.push(
						`Dispensing Unit: ${escape(unit(old))} → ${escape(unit(row))}`
					);
				if (instructions(old).trim() !== instructions(row).trim())
					differences.push(
						`Directions: ${escape(instructions(old) || "Not recorded")} → ${escape(
							instructions(row) || "Not recorded"
						)}`
					);
				if (differences.length)
					changes.push({
						name: row.medication,
						kind: "Changed",
						detail: differences.join("<br>"),
						evidence: `${link(baseline.id)}; ${cited(row)}`,
					});
			}
		}
		for (const [id, old] of previousRows)
			if (!proposedRows.has(id))
				changes.push({
					name: old.medication,
					kind: "Removed from proposal",
					detail: "Compare with the current instructions; a removal is not automatically justified.",
					evidence: `${link(baseline.id)}; current instructions: ${link(current.id)}`,
				});
	}
	const changesBlock = `<h5>Changes in this draft${
		rejected ? " — rejected AI suggestion" : ""
	}</h5>${
		rejected
			? "<p>This comparison describes rejected suggestions. These are not accepted reviewer rows and cannot be approved.</p>"
			: ""
	}
		${
			!baseline
				? "<p>A confirmed comparison prescription is required.</p>"
				: !proposed.length
				? "<p>No proposed rows are available to compare.</p>"
				: !changes.length
				? "<p>No medicine, dosage, form, duration, direction or dispensing-unit changes detected against the displayed prescription.</p>"
				: `<div class="table-responsive"><table class="table table-bordered"><thead><tr><th>Medicine</th><th>Change</th><th>Before → proposed</th><th>Cited sources — verify support</th></tr></thead><tbody>${changes
						.map(
							(change) =>
								`<tr><td>${escape(change.name)}</td><td>${escape(
									change.kind
								)}</td><td>${change.detail}</td><td>${change.evidence}</td></tr>`
						)
						.join("")}</tbody></table></div>`
		}
		${
			doc.summary
				? `<details><summary>AI-written summary${
						rejected ? " (rejected suggestion)" : ""
				  }</summary><p style="white-space:pre-wrap">${escape(doc.summary)}</p></details>`
				: ""
		}`;
	const older = records.filter(
		(r) => r.id !== baseline?.id && !later.includes(r) && !sameDay.includes(r)
	);
	const reportDate = (report) =>
		report.date ||
		[
			...new Set(
				(report.references || [])
					.map((ref) => sources.get(ref.encounter)?.date)
					.filter(Boolean)
			),
		]
			.sort()
			.join(", ");
	const historyBlock = `<details><summary>Earlier history and reports</summary>${
		older
			.map(
				(r) =>
					`<details><summary>${escape(r.date)} · ${escape(r.id)} · ${
						r.prescriptions?.length
							? r.docstatus === 1
								? "Submitted prescription"
								: "Unsubmitted prescription"
							: "Contact notes — no prescription rows"
					}</summary>${header(r)}${notes(r)}${
						r.prescriptions?.length ? table(r.prescriptions) : ""
					}</details>`
			)
			.join("") || "<p>No older encounters supplied.</p>"
	}
		${(context.attached_reports || [])
			.slice()
			.sort((a, b) => reportDate(b).localeCompare(reportDate(a)))
			.map((report) => {
				const extraction = (context.report_extractions || []).find(
					(value) => value.id === report.id
				);
				const pages = extraction?.result?.pages;
				const complete =
					Array.isArray(pages) &&
					pages.length > 0 &&
					pages.length === report.pages &&
					pages.every((page) => page.readable === true);
				const state = complete
					? "Read by AI — verify against original"
					: Array.isArray(pages)
					? "Partially read / unreadable"
					: "Not read by AI";
				const dateLabel =
					report.date ||
					(reportDate(report)
						? `Encounter date: ${reportDate(report)}`
						: "Date not supplied");
				return `<details><summary>${escape(dateLabel)} · ${escape(
					report.filename
				)} · ${state}</summary><p>${(report.references || [])
					.map((ref) => link(ref.encounter))
					.join(", ")}</p>${
					Array.isArray(pages)
						? pages
								.map(
									(page) =>
										`<p>Page ${escape(page.page)} — ${
											page.readable ? "Read" : "Unreadable / incomplete"
										}</p><pre style="white-space:pre-wrap">${escape(
											page.text
										)}</pre><p>${escape(
											(page.uncertainties || []).join("; ")
										)}</p>`
								)
								.join("")
						: "<p>No extracted report text is available.</p>"
				}</details>`;
			})
			.join("")}
		${(context.investigations || [])
			.map(
				(source) =>
					`<details><summary>${escape(source.date)} · ${escape(source.id)} · ${escape(
						source.status
					)}</summary>${Object.entries(source.details || {})
						.map(
							([label, value]) =>
								`<p><strong>${escape(
									label.replaceAll("_", " ")
								)}</strong>: ${escape(
									typeof value === "object" ? JSON.stringify(value) : value
								)}</p>`
						)
						.join("")}</details>`
			)
			.join("")}
		<details><summary>Patient background supplied to the AI</summary>${Object.entries(
			context.patient_history || {}
		)
			.filter(([name]) => !["id", "modified"].includes(name))
			.map(
				([name, value]) =>
					`<p><strong>${escape(name.replaceAll("_", " "))}</strong>: ${escape(
						value || "Not documented"
					)}</p>`
			)
			.join("")}</details></details>`;
	const rawRows = validation.proposal?.items || raw.items || [];
	const findingRows = issues
		.map((issue) => {
			const medicine = issue.medication || rawRows[issue.row - 1]?.medication;
			const location = issue.row
				? `Row ${escape(issue.row)}${medicine ? ` (${escape(medicine)})` : ""}`
				: "Proposal";
			return `<li>${location} — ${escape(issue.field)}: ${escape(issue.reason)}.${
				issue.medication ? ` Medication: ${escape(issue.medication)}.` : ""
			}${issue.source_id ? ` Source: ${link(issue.source_id)}.` : ""}${
				issue.expected_value != null ? ` Expected: ${escape(issue.expected_value)}.` : ""
			}${
				issue.allowed_values?.length
					? ` Allowed: ${escape(issue.allowed_values.join(", "))}.`
					: ""
			}</li>`;
		})
		.join("");
	const missingRef = issues.find(
		(issue) => issue.field === "source_ids" && /missing or unknown source/.test(issue.reason)
	);
	const failedRow = missingRef && rawRows[missingRef.row - 1];
	const failure = failedRow
		? `Row ${missingRef.row} (${failedRow.medication}) cited an encounter that was missing from the supplied history.`
		: doc.failure_reason || "See the validation findings below.";
	const findings = !accepted.length
		? `<div class="alert ${
				doc.status === "Failed" ? "alert-danger" : "alert-info"
		  }" role="status"><strong>No prescription is available for review.</strong><p>${escape(
				doc.status === "Failed"
					? failure
					: "No accepted prescription rows are available to approve."
		  )}</p>${
				doc.status === "Failed"
					? "<p>The saved raw response is a rejected suggestion, not an accepted prescription. No medication rows were applied.</p>"
					: ""
		  }</div>`
		: "";
	return `<section aria-label="Clinical History Used"><h4>Clinical History Used</h4>${
		context.truncated
			? '<p class="text-warning">The supplied history was limited. Check completeness before approving.</p>'
			: ""
	}${currentBlock}${baselineBlock}${changesBlock}${
		context.history_deferred
			? '<p class="text-muted">Use “Load full history and reports” to review the remaining clinical history and extracted reports.</p>'
			: historyBlock
	}</section>
		<h4>Proposed prescription</h4>${findings}${
		adjustments ? `<h5>Applied order rules</h5><ul>${adjustments}</ul>` : ""
	}${issues.length ? `<h5>Validation findings</h5><ul>${findingRows}</ul>` : ""}`;
}
