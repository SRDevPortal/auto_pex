const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

function fixture(call) {
  const handlers = {},
    calls = [],
    buttons = new Map();
  let html = "";
  const sandbox = {
    __: (value) => value,
    frappe: {
      ui: {
        form: {
          on(name, events) {
            handlers[name] = events;
          },
        },
      },
      user: {
        has_role() {
          return true;
        },
      },
      utils: {
        escape_html: (value) =>
          value.replaceAll("&", "&amp;").replaceAll("<", "&lt;"),
      },
      async call(args) {
        calls.push(args);
        return call(args);
      },
    },
  };
  vm.runInNewContext(
    fs.readFileSync(
      path.join(
        __dirname,
        "../auto_pex/doctype/auto_pex_ai_draft/auto_pex_ai_draft.js"
      ),
      "utf8"
    ),
    sandbox
  );
  const frm = {
    doc: {
      name: "DRAFT",
      modified: "v1",
      status: "Ready",
      items: [
        {
          medication: "CREAM",
          dosage: "3 UNIT",
          instruction: "Apply once a day",
        },
      ],
    },
    fields_dict: {
      review_html: {
        $wrapper: {
          text(value) {
            html = value;
          },
          html(value) {
            html = value;
          },
        },
      },
    },
    set_df_property() {},
    set_intro() {},
    add_custom_button(label, action) {
      buttons.set(label, action);
    },
  };
  return { sandbox, handlers, frm, calls, buttons, html: () => html };
}

function projection(full = false) {
  return {
    message: {
      modified: "v1",
      catalog_json: "{}",
      original_response: "{}",
      context_json: JSON.stringify({
        current: { id: "CURRENT", notes: { sr_notes: "Send only cream" } },
        previous: [
          {
            id: "LAST",
            docstatus: 1,
            prescriptions: [
              {
                medication: "CREAM",
                dosage: "3 UNIT",
                instruction: "Apply once a day",
              },
            ],
          },
        ],
        ...(full
          ? { patient_history: { medical_history: "Deferred background" } }
          : { history_deferred: true }),
      }),
    },
  };
}

test("refresh loads only the small review projection; full history is explicitly requested", async () => {
  const f = fixture((args) => projection(args.args.full_history === 1));
  await f.handlers["Auto Pex AI Draft"].refresh(f.frm);
  assert.equal(f.calls.length, 1);
  assert.equal(f.calls[0].method, "auto_pex.ai.audit_storage.get_review");
  assert.equal(f.calls[0].args.full_history, 0);
  assert.equal(f.calls[0].type, "GET");
  assert.ok(f.buttons.has("Approve and Apply"));
  assert.ok(f.html().includes("<mark>Send only</mark> cream"));
  for (const key of [
    "context_json",
    "catalog_json",
    "original_response",
    "configuration_json",
  ])
    assert.ok(!(key in f.frm.doc), key);
  assert.ok(!f.html().includes("Deferred background"));
  await f.buttons.get("Load full history and reports")();
  assert.equal(f.calls.length, 2);
  assert.equal(f.calls[1].args.full_history, 1);
  assert.ok(f.html().includes("Deferred background"));
  assert.ok(!("context_json" in f.frm.doc));
  f.frm.doc.items[0].dosage = "5 UNIT";
  f.sandbox.render_comparison(f.frm);
  assert.ok(
    f.html().includes("5 UNIT"),
    "comparison uses the clinician's current rows"
  );
});

test("failed or mismatched evidence prevents approval controls from appearing", async () => {
  for (const response of [
    () => {
      throw Error("Access revoked");
    },
    () => ({ message: { ...projection().message, modified: "v2" } }),
  ]) {
    const f = fixture(response);
    await f.handlers["Auto Pex AI Draft"].refresh(f.frm);
    assert.ok(!f.buttons.has("Approve and Apply"));
    assert.equal(f.frm.__auto_pex_review, null);
    assert.match(f.html(), /before approving|before reviewing/);
  }
});

test("an older response cannot overwrite a newer request or another draft", async () => {
  const pending = [];
  const f = fixture(() => new Promise((resolve) => pending.push(resolve)));
  const old = f.sandbox.load_review(f.frm, false);
  const current = f.sandbox.load_review(f.frm, true);
  pending[1](projection(true));
  assert.equal(await current, true);
  pending[0](projection(false));
  assert.equal(await old, false);
  assert.ok(f.html().includes("Deferred background"));
  const moved = f.sandbox.load_review(f.frm, false);
  f.frm.doc.name = "ANOTHER-DRAFT";
  pending[2](projection(false));
  assert.equal(await moved, false);
});

test("deferred prescription metadata preserves all unresolved reference choices", () => {
  const f = fixture(() => projection());
  const html = f.sandbox.build_clinical_review({
    items: [],
    context_json: JSON.stringify({
      history_deferred: true,
      previous: [
        { id: "MAY", docstatus: 1, has_prescription: true },
        { id: "JUNE", docstatus: 1, has_prescription: true },
      ],
      proposal_validation: {
        repeat_baseline: { issues: [{ reason: "Choose reference" }] },
      },
    }),
  });
  assert.ok(html.includes("Choose repeat prescription"));
  assert.ok(html.includes("/app/patient-encounter/MAY"));
  assert.ok(html.includes("/app/patient-encounter/JUNE"));
});
