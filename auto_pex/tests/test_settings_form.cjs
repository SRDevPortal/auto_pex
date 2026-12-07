const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

function loadForm() {
	let handlers;
	vm.runInNewContext(
		fs.readFileSync(path.join(__dirname, "../auto_pex/doctype/auto_pex_ai_settings/auto_pex_ai_settings.js"), "utf8"),
		{
			__: (value) => value,
			frappe: { ui: { form: { on: (name, events) => {
				assert.equal(name, "Auto Pex AI Settings");
				handlers = events;
			} } } },
		}
	);
	return handlers;
}

test("expand/collapse controls affect only collapsible sections and never save settings", () => {
	const handlers = loadForm();
	const buttons = {};
	const changes = [];
	const frm = {
		add_custom_button: (label, action) => { buttons[label] = action; },
		layout: { sections: [
			{ df: { collapsible: 1 }, collapse: (value) => changes.push(value) },
			{ df: {}, collapse: () => assert.fail("Top controls must remain visible") },
		] },
		set_value: () => assert.fail("Refresh must not change settings"),
		save: () => assert.fail("No automatic save"),
	};
	handlers.refresh(frm);
	assert.deepEqual(changes, []);
	buttons["Expand All"]();
	buttons["Collapse All"]();
	assert.deepEqual(changes, [false, true]);
});

test("load built-in prompts fills only the selected editor without saving", () => {
	const handlers = loadForm();
	const updates = [];
	const frm = {
		doc: { __onload: { default_prompts: { draft_prompt: "Draft\nDefault", report_prompt: "Report\nDefault" } } },
		set_value: (field, value) => updates.push([field, value]),
		save: () => assert.fail("Must wait for the user to save"),
	};
	handlers.load_default_draft_prompt(frm);
	handlers.load_default_report_prompt(frm);
	assert.deepEqual(updates, [["draft_prompt", "Draft\nDefault"], ["report_prompt", "Report\nDefault"]]);
});
