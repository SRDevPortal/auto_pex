const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

function setup(actions) {
	let handlers;
	const buttons = [];
	const calls = [];
	vm.runInNewContext(fs.readFileSync(path.join(__dirname, "../public/js/ai_followup.js"), "utf8"), {
		__: value => value,
		frappe: {
			ui: { form: { on: (_, events) => { handlers = events; } } },
			user: { has_role: () => true },
			call: args => { calls.push(args); return Promise.resolve({ message: actions }); },
		},
	});
	const frm = {
		doc: { name: "MOCK", sr_encounter_type: "Followup", sr_encounter_place: "OPD", sr_sales_type: "Fresh" },
		is_new: () => false,
		add_custom_button: label => buttons.push(label),
	};
	return { handlers, frm, buttons, calls };
}

test("configured route can display generation buttons outside the former fixed route", async () => {
	const { handlers, frm, buttons, calls } = setup({ generate: true, view: false });
	await handlers.refresh(frm);
	assert.deepEqual(buttons, ["View AI Drafts", "Generate AI Draft", "Regenerate AI Draft"]);
	assert.equal(calls[0].type, "GET");
	assert.equal(calls[0].args.encounter, "MOCK");
});

test("existing drafts remain viewable when the route or enabled setting changes", async () => {
	const { handlers, frm, buttons } = setup({ generate: false, view: true });
	await handlers.refresh(frm);
	assert.deepEqual(buttons, ["View AI Drafts"]);
});

test("ineligible encounter does not offer generation", async () => {
	const { handlers, frm, buttons } = setup({ generate: false, view: false });
	await handlers.refresh(frm);
	assert.deepEqual(buttons, []);
});

test("late visibility response cannot add buttons to a different encounter", async () => {
	const { handlers, frm, buttons } = setup({ generate: true, view: true });
	const pending = handlers.refresh(frm);
	frm.doc.name = "OTHER";
	await pending;
	assert.deepEqual(buttons, []);
});
