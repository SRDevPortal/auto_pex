frappe.ui.form.on("Auto Pex AI Settings", {
	refresh(frm) {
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
