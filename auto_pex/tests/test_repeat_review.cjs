const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const sandbox = {
  frappe: {
    ui: { form: { on() {} } },
    utils: {
      escape_html: value => value.replaceAll("&", "&amp;").replaceAll("<", "&lt;")
        .replaceAll(">", "&gt;").replaceAll('"', "&quot;").replaceAll("'", "&#39;"),
    },
  },
};
vm.runInNewContext(fs.readFileSync(path.join(__dirname,
  "../auto_pex/doctype/auto_pex_ai_draft/auto_pex_ai_draft.js"), "utf8"), sandbox);

test("empty failed prescription shows every finding and escapes audit values", () => {
  let html;
  sandbox.render_comparison({
    doc: {
      status: "Failed",
      items: [],
      catalog_json: "{}",
      context_json: JSON.stringify({ previous: [{id: "BASELINE", date: "2026-11-01", docstatus: 1, prescriptions: [{medication: "MED"}]}], proposal_validation: {
        repeat_baseline: { source_id: "BASELINE", date: "2026-11-01" },
        issues: [
          { row: null, field: "items", reason: "missing medicine", medication: "<img src=x onerror=alert(1)>" },
          { row: 4, field: "source_ids", reason: "unknown source" },
          { row: 5, field: "drug_code", reason: "wrong Item", allowed_values: ["EXACT-ITEM"] },
          { row: 6, field: "dispensing_quantity", reason: "wrong count", expected_value: 2 },
        ],
      } }),
    },
    fields_dict: { review_html: { $wrapper: { html(value) { html = value; } } } },
  });
  for (const text of ["No medication rows were applied", "BASELINE", "missing medicine", "unknown source",
    "EXACT-ITEM", "Expected: 2", "&lt;img"])
    assert.ok(html.includes(text), text);
  assert.ok(!html.includes("<img"));
  assert.ok(html.indexOf("Proposed prescription") < html.indexOf("Validation findings"));
});

test("failed draft without structured diagnostics explains its empty table", () => {
  let html;
  sandbox.render_comparison({
    doc: { status: "Failed", items: [], failure_reason: "Report could not be read", context_json: "{}" },
    fields_dict: { review_html: { $wrapper: { html(value) { html = value; } } } },
  });
  assert.ok(html.includes("No prescription is available for review"));
  assert.ok(html.includes("rejected suggestion, not an accepted prescription"));
  assert.ok(html.includes("Report could not be read"));
});

test("doctor summary shows instructions, latest submitted plan, changes and report reading status", () => {
  const original = {medication: "MED-1", medication_class: "Homeopathic Medicine", dosage: "BID", period: "30 Day", auto_pex_dispensing_quantity: 1, auto_pex_dispensing_uom: "PCS", comment: "twice a day"};
  const context = {
    current: {id: "CURRENT", date: "2026-12-01", notes: {sr_notes: "SEND ONLY MED-1, 2 PCS\nDO NOT SEND MED-2"}},
    previous: [
      {id: "OLDER", date: "2026-10-01", docstatus: 1, notes: {}, prescriptions: [original]},
      {id: "CONTACT", date: "2026-11-28", docstatus: 0, notes: {sr_notes: "Contact only"}, prescriptions: []},
      {id: "LAST", date: "2026-11-01", docstatus: 1, notes: {}, prescriptions: [original]},
      {id: "SAME-DAY", date: "2026-12-01", docstatus: 0, notes: {}, instruction: "Later same-day instruction", prescriptions: []},
    ],
    attached_reports: [{id: "File:1", filename: "report.pdf", pages: 1, references: [{encounter: "LAST"}]}],
    report_extractions: [{id: "File:1", result: {pages: [{page: 1, readable: true, text: "Synthetic report"}]}}],
  };
  const html = sandbox.build_clinical_review({status: "Ready", context_json: JSON.stringify(context), items: [{...original, dispensing_quantity: 2, dispensing_uom: "PCS", source_ids: '["CURRENT"]'}]});
  for (const text of ["Current order instructions", "Last submitted prescription", "Later followups / contact notes", "Changes in this draft", "1 PCS → 2 PCS", "Later same-day instruction", "Read by AI", "report.pdf", "<mark>SEND ONLY</mark>", "<mark>DO NOT SEND</mark>", "/app/patient-encounter/LAST", "Cited sources — verify support"])
    assert.ok(html.includes(text), text);
  assert.ok(html.includes('<details><summary>Earlier history and reports'));
  assert.ok(!html.includes('No prescription is available for review'));
  assert.ok(html.indexOf('Last submitted prescription') < html.indexOf('Changes in this draft'));
});

test("saved failed row is named above the empty prescription grid", () => {
  const html = sandbox.build_clinical_review({status: "Failed", items: [],
    original_response: JSON.stringify({items: [{}, {}, {}, {medication: "VC-04 (DROPS) 30ML"}]}),
    context_json: JSON.stringify({failure: {issues: [{row: 4, field: "source_ids", reason: "missing or unknown source references"}]}}),
  });
  assert.ok(html.includes('Row 4 (VC-04 (DROPS) 30ML) cited an encounter that was missing from the supplied history.'));
  assert.ok(html.includes('Changes in this draft — rejected AI suggestion'));
});

test("raw JSON is retained under a collapsed native Technical details section", () => {
  const metadata = JSON.parse(fs.readFileSync(path.join(__dirname, '../auto_pex/doctype/auto_pex_ai_draft/auto_pex_ai_draft.json'), 'utf8'));
  const order = metadata.field_order;
  assert.ok(order.indexOf('review_html') < order.indexOf('items'));
  assert.ok(order.indexOf('technical_details') > order.indexOf('items'));
  assert.equal(metadata.fields.find(field => field.fieldname === 'technical_details').collapsible, 1);
  for (const field of ['context_json', 'original_response', 'catalog_json', 'configuration_json'])
    assert.ok(order.indexOf(field) > order.indexOf('technical_details'));
});

test("malformed rejected rows still explain failure instead of breaking review", () => {
  for (const items of [null, {}, [null, "invalid"]]) {
    const html = sandbox.build_clinical_review({status: "Failed", items: [], original_response: JSON.stringify({items}), failure_reason: "Invalid proposal"});
    assert.ok(html.includes('No prescription is available for review'));
    assert.ok(html.includes('Invalid proposal'));
  }
});

test("older failure audit can display its issues without new baseline metadata", () => {
  let html;
  sandbox.render_comparison({
    doc: { items: [], context_json: JSON.stringify({ failure: { issues: [
      { row: 1, field: "source_ids", reason: "unknown source" },
    ] } }) },
    fields_dict: { review_html: { $wrapper: { html(value) { html = value; } } } },
  });
  assert.ok(html.includes("unknown source"));
});
