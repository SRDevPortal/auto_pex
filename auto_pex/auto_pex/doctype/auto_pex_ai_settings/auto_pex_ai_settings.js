frappe.ui.form.on("Auto Pex AI Settings", {
	refresh(frm) {
		for (const [field, options] of Object.entries(frm.doc.__onload?.route_options || {})) {
			frm.set_df_property(field, "options", options);
		}
		frm.set_query("prescription_print_format", () => ({
			filters: { doc_type: "Patient Encounter", custom_format: 1, standard: "No" },
		}));
		frm.set_query("dispensing_uom", "quantity_defaults", () => ({
			filters: { name: ["in", (frm.doc.allowed_item_uoms || []).map(row => row.uom).filter(Boolean)] },
		}));
		frm.add_custom_button(__("Expand All"), () => {
			for (const section of frm.layout.sections || []) {
				if (section.df?.collapsible) section.collapse(false);
			}
		});
		frm.add_custom_button(__("Collapse All"), () => {
			for (const section of frm.layout.sections || []) {
				if (section.df?.collapsible) section.collapse(true);
			}
		});
	},
	load_default_draft_prompt(frm) {
		return frm.set_value("draft_prompt", frm.doc.__onload.default_prompts.draft_prompt);
	},
	load_default_report_prompt(frm) {
		return frm.set_value("report_prompt", frm.doc.__onload.default_prompts.report_prompt);
	},
});
