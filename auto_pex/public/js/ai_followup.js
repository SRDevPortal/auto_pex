frappe.ui.form.on("Patient Encounter", {
	async refresh(frm) {
		if (frm.is_new() || !frappe.user.has_role("Auto Pex AI Reviewer")) return;
		const name = frm.doc.name;
		const request = (frm.__auto_pex_actions_request || 0) + 1;
		frm.__auto_pex_actions_request = request;
		const { message: actions } = await frappe.call({
			method: "auto_pex.ai.workflow.encounter_actions",
			args: { encounter: name },
			type: "GET",
		});
		if (frm.doc.name !== name || frm.__auto_pex_actions_request !== request) return;
		if (!actions?.view && !actions?.generate) return;
		frm.add_custom_button(
			__("View AI Drafts"),
			() => {
				frappe.set_route("List", "Auto Pex AI Draft", { encounter: frm.doc.name });
			},
			__("AI Follow-up")
		);
		if (!actions.generate) return;
		const generate = async (regenerate) => {
			if (frm.is_dirty()) {
				frappe.msgprint(
					__("Save the encounter and updated notes before generating a draft.")
				);
				return;
			}
			const result = await frappe.call({
				method: "auto_pex.ai.workflow.request_draft",
				args: { encounter: frm.doc.name, regenerate },
				freeze: true,
				freeze_message: __("Queuing AI draft"),
			});
			if (result.message) frappe.set_route("Form", "Auto Pex AI Draft", result.message);
		};
		frm.add_custom_button(__("Generate AI Draft"), () => generate(0), __("AI Follow-up"));
		frm.add_custom_button(__("Regenerate AI Draft"), () => generate(1), __("AI Follow-up"));
	},
});
