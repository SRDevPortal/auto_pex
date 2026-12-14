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
		doc: {},
		set_query: () => {},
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

test("route dropdowns follow encounter metadata and unit choices follow the allowed table", () => {
	const changes = [];
	const queries = {};
	const frm = {
		doc: { __onload: { route_options: { route_encounter_place: "Online\nOPD\nNew Place" } }, allowed_item_uoms: [{ uom: "Bottle" }] },
		set_df_property: (...args) => changes.push(args),
		set_query: (field, table, fn) => { queries[field] = fn || table; },
		add_custom_button: () => {},
		set_value: () => assert.fail("Refresh must not overwrite saved choices"),
	};
	loadForm().refresh(frm);
	assert.deepEqual(changes[0], ["route_encounter_place", "options", "Online\nOPD\nNew Place"]);
	assert.equal(queries.dispensing_uom().filters.name[1][0], "Bottle");
	assert.equal(queries.prescription_print_format().filters.doc_type, "Patient Encounter");
});
