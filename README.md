### Auto Pex

Automated medication template and practitioner mapping for Patient Encounters

### Item and Item Group Template mappings

`Auto Pex Item Mapping` supports two Mapping Types. Existing records migrate to
**Item** without changing names, active state, conditions, or prescription settings.
New records use generated names; their Mapping Target title identifies the source.
Only one mapping is allowed per Item or per Item Group Template, including inactive
mappings. Edit or reactivate the existing mapping rather than creating a duplicate.

- **Item:** with no `item_group_template` selected on the encounter, exactly one
  `sr_pe_order_items` row is required. The original conditions and output logic apply.
- **Item Group Template:** select a template mapping for the encounter-level
  `item_group_template` link. It takes precedence even for a single order row.
  Missing, inactive, or ineligible template mappings never fall back to Item mappings.
  The referenced template must exist and be active. This mode requires the site's
  `Item Group Template` DocType; Item-only sites do not need to install it.

Template Item Validation defaults to **Exact items and quantities**. It compares
aggregated item codes and positive quantities against the template's current `items`
(`item_code`, `qty`), ignoring row order and prices. **Selected template** explicitly
allows customized invoice contents but still requires valid, nonempty order rows.
A later template edit can therefore affect exact matching of unsaved encounters.

Both types share the existing eligibility checks, AI prescription protection,
medication routing, practitioners, diet chart, and configured output status. They run
once through `before_save` on draft encounters; submitted encounters are not rewritten.
Set the mapping's Current Encounter Status to the actual workflow trigger (for example,
Payment Approval). A payment status transition must use document save hooks.

After deploying, run `bench --site YOUR_SITE migrate` before restarting web/workers.
The `add_mapping_targets` patch backfills typed target keys without saving encounters.
Do not start new code against the old schema. Template mappings are not created or
activated automatically, and historical encounters are not reprocessed.

Applied mappings and skip reasons are recorded with encounter IDs in the `auto_pex`
logger (site and bench log files). These diagnostic logs describe hook execution;
they are not proof that the surrounding transaction subsequently committed.

Database-free regressions:

```bash
./env/bin/python -m unittest auto_pex.api.test_encounter_hooks auto_pex.api.test_mapping
```

### AI follow-up prescription drafts

Auto Pex can generate a clinician-reviewed draft for a **draft Patient Encounter** with
`sr_encounter_type = Order`, `sr_encounter_place = Online`, and `sr_sales_type = Repeat`.
Fresh-patient item mappings continue to use the existing rules. While AI is enabled,
matching repeat encounters bypass template mapping. Any encounter with an AI draft
remains protected from template replacement even if AI is subsequently disabled.

The model has no write tools. Clinical history is read through a permission-checked
GET API. Only the application applies a reviewed prescription, in the same database
transaction as its configured encounter-status transition. Approval does not submit
the encounter or impersonate a practitioner.

Historical clinical notes are data, not instructions to the AI. Medication-change
directions in the **current Order encounter's clinical notes** instruct the draft:
for example, “add Medicine A” or “remove Medicine B.” Additions cite that encounter;
removals are omitted from the proposed prescription and explained in its summary.
The proposal contains the complete prescription, not just the changed rows.
These directions still require valid catalog identifiers, configured prescribing
constraints and clinician approval. If a requested new medicine is not already in
the permitted catalog, add its exact Medication ID under **Additional Permitted
Medications**. Ambiguous or unsupported changes are reported for review.
After a prompt-policy update, regenerate pending drafts before approval.

#### Bharat prescription and invoice scanning workflow

Open **Auto Pex AI Settings > Prescription and Billing Rules** to edit the policy.
The **Medicine Form Rules** table controls each form's **Dosage Meaning**, **Default Packs**
and **Allow Order Override**. **Dispensing Unit Is Optional** controls whether
the unit may be omitted. Dispensing Quantity is no longer used by Auto Pex. Generation, validation, review and approval use these saved values;
the prompt and audit snapshots include the same policy. Each change invalidates pending drafts.
Form names match Medication master Dosage Form names without changing those masters. Adding a
new form needs no code change. Forms without a rule use administration-schedule validation.

The initial Bharat values below are installed once. Future migrations preserve saved rules,
including an intentionally empty table or unchecked optional-dispensing setting. The section
is visible below the connection controls; it is separate from **Unit Defaults** (the existing defaults table).

Dispensing Quantity is excluded from model input/output, review fields and comparisons, validation,
missing-quantity warnings and approval writes. Historical quantity columns remain hidden and read-only;
existing values are preserved. Dispensing Unit remains optional with the initial settings and, when supplied,
must be a permitted Item unit. Planned pack counts remain in the form rules and N UNIT Dosage.
Staff scanning the Sales Invoice determines actual supplied quantities; generation and
approval do not create invoices or alter scanned order-item quantities.

| Medicine form | Dosage | Instruction |
| --- | --- | --- |
| Drops | Preserve the prescribed administration schedule; each selected medicine represents one pack. | Preserve medicine-specific directions. |
| Syrup | Default `2 UNIT`, or an explicit current-order pack count. | Authorized administration directions, separate from planned packs. |
| Cream | Default `3 UNIT`, or an explicit current-order pack count. | Authorized application directions, separate from planned pieces. |

The saved form rules take precedence over legacy dispensing defaults. They never change Medication
masters or Strength. Existing ERP Dosage identifiers are required; missing identifiers are reported,
not created. Syrup/cream UNIT labels need no administration schedule. Written instructions are
checked separately for missing/conflicting directions, with source checks on explicit pack orders.

`Send only 2 pieces of Le Cream` selects exactly that cream at `2 UNIT`.
`Add Only 2 units of Syrup` selects one syrup only when the latest submitted plan identifies
exactly one supported syrup. It does not choose between multiple syrups using catalog descriptions.
Named requests support exact names, catalog aliases and names without their trailing pack size.
Current totals can be separate sentences or rich-text paragraphs, including
`Patient improved. Send 5 pieces of Le Cream` and
`Repeat last prescription. Send 6 pieces of Le Cream`. The planned-pack validator handles
these current orders without also applying the legacy name-first PCS/Nos parser. Each
counted medicine in an `and` list retains its own total. Incremental wording such as
`Add 2 more pieces`, signed counts, conflicting totals and unresolved prose require review;
they must not silently fall back to the default. Both `N UNIT` and `N UNITS` ERP labels work.
Unrecognized exclusive orders, conflicting counts and ambiguous products require clarification.
Current order requests come from Order/Followup Notes (`sr_notes`) or encounter instructions.
Historical notes are not new orders. A pack-only request preserves authorized directions and cites
their source; it does not authorize a new administration regimen.

Preparation records excluded medicines and planned-pack adjustments, retaining the raw AI response.
Approval independently rechecks the same rules, including any clinician edits. Prompt version
`followup-v21-current-pack-order-clauses` invalidates older pending drafts; regenerate after deployment.
For staging acceptance, migrate the app schema, restart web/workers, and apply the explicit Bharat
print-directions patch described below. Then exercise the five supplied cream, override, syrup-only,
drops and invoice-scanning scenarios. Local synthetic tests are in `test_form_policy.py` and
`test_repeat_review.cjs`; they do not establish live worker/browser or staging acceptance.

The 2026-12-14 local recheck added `test_pack_order_variants.py` and the GET-only
`auto_pex/tests/replay_bharat_pack_matrix_readonly.py`. The replay uses live Bharat Medication,
linked Item, Dosage, duration and print-format records, with synthetic order notes, directions,
provider output, persistence and reviewer identity. Its 33 cases execute local generation,
approval and actual prescription-row rendering: Cream/Syrup/Oil defaults, explicit 5/6/10
totals, surrounding notes, repeat-plus-total and exclusive orders. It checks no prescription
writes during generation, one application at approval, duplicate rejection, preserved Strength,
directions and history, no dispensing quantity, and no changes to scanned invoice items.
Oil's two-pack default is a mock value only; the replay does not add an Oil rule to Bharat.
The live Dosage identifiers include `5 UNITS`, `6 UNITS` and `10 UNITS`.
The completed recheck passed 234 AI tests, 33 API/mapping tests and 12 JavaScript tests,
plus the 33 live-master mocks and rollback-only site/print/mapping smoke checks. A broader
GET-only audit inspected 11 historical failed drafts and 12 medicines with no linked Item
mismatches. Seven old drafts lack a complete saved proposal/catalog/history for exact replay;
they are not counted as successful replays. The four reported drafts were checked separately
through preparation and validation, including explicit reviewer-source mocks where required.
The print rendering uses a locally patched copy; the live print patch is still pending.
Local database, print maintenance and mapping smoke tests roll back their fixtures.
Live AI generation, an actual clinician approval session and the untagged payment image
remain separate staging checks. No model calls or remote writes occur in these replays.

The failed syrup draft can be replayed through local validation without changing Bharat:
`env/bin/python apps/auto_pex/auto_pex/tests/replay_bharat_forms_readonly.py` from the bench directory.
It uses the existing Bharat credential section in `.env.local`, performs two GET requests, and
reports row counts, validation results and print-patch status without storing clinical snapshots.

#### Repeat potency rule

Open **Auto Pex AI Settings → Repeat Potency Rule** to enable/disable automatic replacement and edit
**Source Potency** and **Replacement Potency**. Defaults preserve Bharat's existing 30-to-36 rule.
Values are positive whole-number potencies, not Strength values or potency scales. Exact matching,
allowed-list checks, clinician review, historical preservation and exclusive-order scope always apply.
Disabling replacement does not authorize blocked or unavailable medicines. Saving any of these settings
invalidates pending drafts: regenerate them before approval. The migration seeds only missing settings
and preserves a saved disabled state or custom potency pair. No Medication masters are changed.

The current allowed medication list also governs the verified repeat potency rule. For an explicit
repeat or a named continuation of a homeopathic medicine recorded at the configured source potency,
keep that potency if it is still allowed. Otherwise, use the configured replacement potency only when exactly one allowed, active match
has the same exact medicine identity, pack size, medicine class and dosage form, with one permitted
linked Item. Names are matched conservatively; synonyms, ingredient mentions and fuzzy names do
not establish identity. Strength is not used as potency. Historical source-potency records do not reauthorize
a medicine omitted from the current catalog/additional list or blocked by enforced rules.

The draft uses the resolved Medication and Item directly, with its existing schedule and directions;
no separate potency-change notice is added. The historical prescription and Medication masters stay
unchanged. Ambiguous names/items, missing matches and explicit requests for the source potency require
clinician review. Exclusive orders take priority: syrup-only orders include neither potency.
Generation and approval use the same resolution checks. Regenerate old drafts after prompt version
`followup-v19-repeat-reference-review-text`. Regression coverage is in `auto_pex/ai/test_potency.py`
and `auto_pex/ai/test_potency_settings.py`.

Non-Arsenic mocks in `auto_pex/ai/test_nonarsenic_potency.py` cover Causticum, Bryonia Alba and
Sulphur, including mixed repeats, ambiguous targets/Items, explicit 30 requests and syrup-only orders.
To repeat the GET-only ERP verification from the bench directory, run
`env/bin/python apps/auto_pex/auto_pex/tests/replay_bharat_potency_readonly.py`.
It reads current Bharat settings, Medication masters and linked Items, then validates synthetic orders
locally. It does not call a model or create, approve or change any ERP prescription. The fixture expects
Arsenic Album, Causticum and Bryonia Alba at 36, and Sulphur at 30; a changed live catalog can fail these
expectations and must be investigated rather than treated as authorization to update the ERP.

#### Install and configure

After updating the app, install its Python dependencies and migrate the target site:

```bash
cd /path/to/frappe-bench
./env/bin/pip install -e apps/auto_pex
bench --site YOUR_SITE migrate
```

Restart existing web and worker processes using your normal bench deployment process.
The migration creates the `Auto Pex AI Reviewer` role and hides the legacy
`Clinical notes ready for AI` checkbox. AI is disabled by default.

1. Open **Auto Pex AI Settings** as a System Manager.
2. Select three distinct, active `SR Encounter Status` records: eligible, draft review,
   and clinician approved. These must also be permitted by your clinic's existing
   encounter workflow. No status names are invented or hardcoded by Auto Pex.
3. Enter your OpenAI model ID (supporting Responses API Structured Outputs and PDF/image inputs) and API
   key in the Password field. Paste the team-maintained medicine catalog and
   clinician-approved prescribing guidance using the format documented below. These
   credentials stay server-side; never put them in browser code or Git.
4. Choose **Local read-only API** for this site's records. For a remote source,
   configure an HTTPS GET endpoint implementing the contract below and the complete
   Authorization header for a read-only service account. Redirects are rejected.
5. Configure lookback, history count, timeout and retries. The medication catalog
   combines pasted mappings with active medications from historical prescriptions. To permit additional
   medications, list exact Medication IDs in **Additional Permitted Medications**.
   The deduplicated union of pasted, additional and historical medicines supports up to
   150 entries by default, controlled by Maximum Catalog Medicines. Larger catalogs fail explicitly rather than being truncated.
   Read permissions and active, supported medication checks still apply.
6. Configure prompts, data and rules directly on the settings form. Workflow, model, credential and
   request-limit controls remain visible at the top as before. The 10 prompt, rule and data sections are
   collapsed by default; open only the section you need, or use **Expand All / Collapse All**:

   - **Prescription Instructions / Prompt** retains your general clinic guidance.
   - **Repeat Prescription Instructions** adds repeat-specific guidance and explanations.
   - **Quantity Instructions** adds dispensing guidance and clarification requirements.
   - **Dosage and Directions Instructions** adds guidance for dose, frequency, duration and wording.
   - **Review Explanation Instructions** controls language, tone and detail of AI explanations.
   - **Base Drafting Prompt** lets you edit the base drafting guidance. Use **Load Built-in
     Drafting Prompt** to start from the current built-in text, then edit and Save. Blank uses
     the built-in version. The application appends its mandatory output/evidence contract to
     every base prompt, and server validation still applies.
   - **Clinical History and Data** contains interpretation guidance, history source, remote
     credentials, lookback and encounter limits. Interpretation guidance does not change which
     records are collected or grant access to additional records.
   - **Medicine Catalog and Formulations** contains catalog guidance, CSV formulations, extra
     permitted Medication IDs and the maximum draft medicine count.
   - **Report Reading** contains an editable extraction prompt, **Load Built-in Report Prompt**,
     optional separate report model and response-token limit. Blank model uses the drafting
     model. Report prompts apply only to extraction; clinical drafting guidance is not sent to
     the report reader. Every page must still be accounted for and unreadable content flagged.
   - The always-visible connection controls contain the drafting model, credential, response-token
     limit, timeout and retries. Token limits must be 1,000–32,000 and supported by the selected model.
   - **Unit Defaults** is an editable table: Medication, Linked Item, Duration and Unit. Legacy counts are hidden and ignored.

   The optional clinic guidance fields are appended to every prescription request and saved verbatim in
   its audit snapshot. Blank fields retain the existing behavior. All prompt fields combined have
   a 200,000-byte UTF-8 limit; oversized instructions fail instead of being truncated. Prompt
   preferences cannot bypass source, medicine, Item, dosage or unit validation. Use Medicine Form Rules for planned pack counts; prose alone does not create a deterministic pack rule.

   Each defaults row requires a linked active Item and a unit selected in Allowed Item Units (PCS/Nos by default). The medicine must already be permitted by the catalog/history. Clear current quantity
   overrides take precedence for that medicine; other rows retain their defaults. Editing a prompt
   or table row invalidates pending drafts through the configuration hash: save, then regenerate.
   Existing approved prescriptions are unchanged. Bharat's form rules above govern planned packs;
   the legacy table governs supplied units for other forms only. Changing a retired count has no effect on the configuration hash.

   Advanced restrictions remain under **Enforced Medicine Rules**, for example:

   ```json
   {
     "EXACT-MEDICATION-ID": {
       "dosages": ["EXACT-DOSAGE-ID"],
       "periods": ["EXACT-DURATION-ID"],
       "drug_codes": ["EXACT-ITEM-ID"],
       "blocked": false
     }
   }
   ```

   Omit a restriction to allow the corresponding catalog values. An empty array
   allows no values. Rules are checked on generation, edits and approval; prose
   guidance is sent to the model and is not a deterministic clinical rule engine.
7. Assign **Auto Pex AI Reviewer** to authorized clinicians alongside their existing
   healthcare permissions. They need read access to patients, source encounters and
   medication catalogs, and write access to the target encounter. Approval also
   requires a Healthcare Practitioner linked to the signed-in user.
8. Enable AI. Optionally enable automatic generation and select an enabled automation
   user with the reviewer role and the required record permissions. Automatic jobs
   use that user's access, not unrestricted Administrator access.

The history limit is intentional: truncated history and unsubmitted historical
encounters produce review warnings. Missing prior prescriptions or current notes
prevent generation. This implementation supports dosage-reference prescriptions;
interval regimens and strength changes require manual clinical review. Medication
identifiers, forms, strengths, linked items and allowed dosage/duration values are
checked against the local catalog. This is not an interaction-checking or diagnostic
engine; a licensed clinician remains responsible for clinical suitability.

#### Clinician workflow

Explicit `REPEAT LAST FOLLOW UP` or `REPEAT LAST PRESCRIPTION` instructions now select
the latest submitted prescription with medication rows from the supplied history before
the model prepares quantities. Newer notes-only encounters are not prescription baselines.
The proposal must preserve the selected plan's complete medicine list across all three
classes and cite that prescription. Same-date competing prescriptions, newer unsubmitted
prescriptions, unresolved Medication IDs, or repeat notes also containing changes,
exclusions or ambiguous pack counts require clarification/manual review. This is a bounded
check for these explicit repeat phrases, not a general natural-language order interpreter.

Validation collects all applicable discrepancies, including omitted/extra medicines,
historical citations that do not contain the cited medicine, unknown encounter references
in row rationales, exact linked Item mismatches, and dispensing errors. Invalid proposals
accept zero rows. The draft's **Validation findings** section displays all findings and the
selected baseline. Original output and structured diagnostics remain in the audit snapshot.
The same checks apply on draft edits and approval. Regenerate older pending drafts after
updating: the prompt-policy version changed; existing failed audit records are not rewritten.

**Clinical History Used**, directly above **Proposed Prescription**, shows the exact current
Order notes and same-day Followup notes, the last submitted prescription with its encounter
link, and additions, removals and changes with before/after values and cited sources.
Rejected proposals are labelled as rejected suggestions, never accepted prescription rows.
Later contact notes are separate from the prescription baseline. Earlier encounters and
reports are collapsible; report entries show filenames, dates and whether extraction succeeded.
An empty failed proposal shows its reason and available row-level findings above the table.
Raw history, proposals and other audit fields remain accessible in the collapsed **Technical
details** section. Older snapshots can only display information actually saved at generation.

Local history includes readable same-day Followup records created after the current Order,
within the existing history limit. Later Orders and future-day records remain excluded.
Sources include `encounter_type` and `created_at`; remote adapters should supply these fields
for equivalent display. Same-day instructions participate in repeat-conflict detection.

For administration-schedule forms with explicit once/twice/three/four-times-daily directions, validation checks the selected
ERP dosage definition has a usable schedule with the matching number of administrations.
This bounded check does not interpret arbitrary regimens or choose a replacement dosage.
Syrup and cream use planned packs in Dosage and validate written directions separately.
Unchanged repeats preserve form and directions, and Drops retain their baseline schedule. Free-text directions
are stored in `Drug Prescription.comment`; destination print formats must display that field.
The targeted Bharat print fix in `auto_pex.ai.print_formats` displays saved free-text directions
in all three medication tables. Nonblank `comment` takes precedence; blank comments retain the
existing instruction fallbacks. Directions are escaped as plain text and preserve line breaks.
This does not change dosage, quantities, or the saved prescription.

The maintenance function updates only the three recognized instruction blocks in the existing
custom **Bharat Patient Encounter** format. It preserves the rest of the site's HTML, rejects
unexpected/partially modified templates, and keeps the previous HTML in Version history. It is
idempotent and deliberately requires an explicit site command; it is not an automatic migration.
From the bench directory, preview first, then apply on the intended authorized site:

```bash
bench --site YOUR_LOCAL_SITE execute auto_pex.ai.print_formats.update_bharat_print_format
bench --site YOUR_LOCAL_SITE execute auto_pex.ai.print_formats.update_bharat_print_format --kwargs '{"dry_run": false}'
```

The template must already exist on the target site. A copy fetched read-only from Bharat was
patched and saved on `site1.local`; no default print selection was changed. Bharat production
has not been updated. Regression tests render the actual prescription sections with synthetic
data. Local Frappe HTML rendering, save/version checks, and standalone wkhtmltopdf output pass;
the local ERP PDF endpoint still needs its missing built-asset manifest restored before an
end-to-end print check. Live print acceptance remains pending deployment.

For repeat unit defaults on forms without a Medicine Form Rule, use **Unit Defaults**.
Existing `repeat_dispensing` entries in **Enforced Medication Rules** remain supported for
exact Item, duration and unit matching. Their old `dispensing_quantity` values are ignored.
Do not duplicate the same Medication/Item/duration in both sources. Planned pack counts are
configured through Medicine Form Rules, with explicit current-order overrides where enabled.
No count is inferred from Strength or bottle volume; historical prescriptions remain unchanged.

For a repeat with a different total quantity, enter a medicine-specific instruction in
the current Order note/instructions or a supplied same-day Followup note/instructions:

```text
Repeat last prescription.
Send BL-04 - 3 PCS
Send ED-10 - 2 PCS
```

These are syntax examples, not clinical quantity recommendations; each medicine must
already belong to the intended repeat prescription. Exact Medication names, historical
linked Item names, or unique product codes such as BL-04 are supported. If a code matches
multiple medicines/pack sizes, use the exact name. Give each medicine its own count and unit,
separated by newlines, semicolons or `and`. `PC`/`PCS` normalize to `PCS`; `Nos` remains `Nos`.
The chosen Item must permit that unit. Bottles, packs, missing units, fractional/negative
counts, conflicting notes, additions and exclusions still require clarification.

Current pack instructions remain evidence and must cite the current instruction and repeat
prescription. Their unit overrides the matching default. For forms configured as Planned Packs,
the current-order count is represented in Dosage. Administration schedules and directions remain
protected. No separate dispensing count is requested or copied to the encounter.
Regenerate pending drafts after this schema update (`followup-v20-no-dispensing-quantity`).

- Save an eligible encounter with clinical notes; no readiness checkbox is required.
- Keep **Submit Orders on Save** off while using this draft workflow; encounters with
  that option enabled are ineligible to avoid creating medication requests during review.
- Use **AI Follow-up > Generate AI Draft**, or let the configured automatic job run.
  Generation happens on the long queue; keep short and long workers running.
- Once a usable draft is ready, the encounter moves to **Status before clinician approval**.
  Approval applies **Status after Clinician Approval**; both statuses remain configurable.
- Unchanged saves reuse the latest draft, including failed drafts (use **Regenerate** to retry).
  Changed clinical inputs automatically replace unapproved drafts, including while awaiting
  review. Old drafts remain **Stale** for audit and cannot be approved. Approved drafts
  are never automatically replaced.
- Open **View AI Drafts**. Use **Refresh Status** to see job completion. The draft
  shows previous prescriptions, current notes, proposed rows, source IDs and rationale.
- Edit proposed rows and instructions if needed. Document resolution of any warnings
  and check the concerns-reviewed checkbox. Save edits before approving or rejecting.
- **Approve and Apply** re-reads the history and catalog, checks permissions and source
  versions, applies the three medication-class tables and sets the approved status.
  Existing rows in those tables are replaced by the reviewed proposal.
- **Reject** records the reviewer and reason and leaves the encounter unchanged.
  **Regenerate** creates a new audit record and supersedes the older draft.

New notes, changed prescriptions, changed AI configuration, or changed source history
invalidate approval. Pending drafts are marked stale on encounter edits; external
history is checked when generation completes and again when approval is requested.
Local source parents are locked during final approval. Remote systems cannot share
the local transaction: their response must accurately reflect current versioned
records, and a change after the last GET is outside this application's lock boundary.
There is no readiness-checkbox requirement; save complete clinical notes before requesting a draft.

If AI cannot support a draft, no prescription or encounter-status change is made.
An unable-to-draft result cannot be approved by merely editing the rows. Complete the
notes and regenerate or prescribe manually. Timeouts and invalid outputs leave the
encounter unchanged. Interrupted jobs expire after an hour through the hourly
scheduler, and require explicit regeneration rather than repeated automatic billing.

#### Read-only history API

```text
GET /api/method/auto_pex.ai.history.get_history
    ?encounter=ENCOUNTER-ID&history_days=365&history_limit=20
```

Authentication and Frappe record permissions are required. The patient's identity is
derived from the encounter. Calling this endpoint never writes clinical records.
Local generation calls this same handler directly without loopback HTTP credentials.

A remote endpoint receives the same query parameters and must return this object,
either directly or wrapped in Frappe's `message` key:

```json
{
  "patient_id": "EXACT-LOCAL-PATIENT-ID",
  "encounter_id": "CURRENT-ENCOUNTER-ID",
  "truncated": false,
  "investigations": [],
  "investigations_truncated": false,
  "patient_history": {
    "modified": "2026-10-13 09:00:00",
    "age_years": 40,
    "sex": "Female",
    "allergies": "Documented findings or explicitly unknown",
    "medication": "Documented current use or explicitly unknown",
    "medical_history": "Updated medical history",
    "surgical_history": "Documented history"
  },
  "current": {
    "id": "CURRENT-ENCOUNTER-ID",
    "date": "2026-10-13",
    "modified": "2026-10-13 09:00:00",
    "docstatus": 0,
    "status": "YOUR-ELIGIBLE-STATUS",
    "notes": {
      "sr_complaints": "Updated complaint",
      "sr_observations": "Updated observations",
      "sr_investigations": "Updated results",
      "sr_diagnosis": "Documented diagnosis",
      "sr_notes": "Updated follow-up notes"
    },
    "instruction": "",
    "prescriptions": []
  },
  "previous": [
    {
      "id": "PREVIOUS-ENCOUNTER-ID",
      "date": "2026-09-13",
      "modified": "2026-09-13 09:00:00",
      "docstatus": 1,
      "status": "YOUR-APPROVED-STATUS",
      "notes": {"sr_notes": "Previous clinical notes"},
      "instruction": "Previous instructions",
      "prescriptions": [
        {
          "medication_class": "Ayurvedic Medicine",
          "medication": "EXACT-MEDICATION-ID",
          "drug_code": "EXACT-ITEM-ID",
          "dosage": "EXACT-DOSAGE-ID",
          "period": "EXACT-DURATION-ID",
          "dosage_form": "EXACT-FORM-ID",
          "strength": 10,
          "strength_uom": "mg",
          "dosage_by_interval": 0,
          "interval": null,
          "interval_uom": null,
          "sr_drug_instruction": "Previous instructions",
          "comment": ""
        }
      ]
    }
  ]
}
```

Supported classes are `Ayurvedic Medicine`, `Homeopathic Medicine` and `Allopathic
Medicine`. Preserve document IDs, dates and modification timestamps. Exclude cancelled
records, future records and other patients. API field names that differ from this
contract need an adapter at the source. Previous records represent historical
prescriptions, not proof of current medication use.

#### Data handling and validation

Structured history forwards only allowlisted clinical fields; separate patient IDs,
names and contact fields are excluded. Encounter report reading additionally sends the complete
original PDF/image to OpenAI. Those files, their names and free-text notes may contain patient
identifiers. Review data-sharing and retention arrangements before enabling. The Responses request uses `store: false`; this does not itself remove
all provider retention. See [OpenAI data controls](https://developers.openai.com/api/docs/guides/your-data)
and [Structured Outputs](https://developers.openai.com/api/docs/guides/structured-outputs).

Drafts store clinical snapshots, original responses, edited prescriptions, prompt/model
versions, token usage and reviewer decisions as restricted clinical audit records.
Application deletion is blocked; define retention through your organization's controlled
clinical-record process. Error messages exclude remote response bodies and credentials.
No real patient data needs to leave the site to run the automated tests:

```bash
./env/bin/python -m unittest auto_pex.ai.test_followup -v
./env/bin/python -m unittest auto_pex.ai.test_catalog_requirements auto_pex.ai.test_investigations auto_pex.ai.test_reports auto_pex.ai.test_report_scope auto_pex.ai.test_storage -v
./env/bin/python -m unittest auto_pex.ai.test_legacy_prescriptions -v
bench --site YOUR_SITE execute auto_pex.ai.test_site_integration.run
```

These tests use mocked network responses. Validate configured status transitions and
clinician-reviewed sample cases in your staging environment before enabling automatic
generation. An OpenAI model's structured output is not a clinical accuracy guarantee.

#### Pasted catalog and prescribing instructions

The team maintains all formulations, medicine choices, clinical rules and instructions.
Open **Auto Pex AI Settings** and paste the catalog into **Medicine Catalog and
Formulations** and the complete prescribing prompt into **Prescription Instructions / Prompt**
(the existing `prescribing_constraints` field). No uploads or composition records are needed.
The upgrade disables **Generate when eligible encounter is saved** once. Populate both fields,
verify a manually generated draft with a clinician, and only then enable automatic generation.
Manual generation also requires **Enable AI Follow-up Drafts**, model/credentials and workflow configuration.

Accepted format is UTF-8 CSV text with exact, case-sensitive column headers:

```csv
code,medication_id,name,formulation,drug_code
TEAM-CODE,EXACT-ERP-MEDICATION-ID,Team display name,"Team-supplied formulation, including commas
and additional lines",EXACT-LINKED-ITEM-ID
```

This is a format example, not clinical content. `medication_id` and `formulation` are required
columns and must be nonempty on every row. `code`, `name` and `drug_code` are optional columns.
Double embedded quotes (`""`) inside quoted values. A UTF-8 BOM and Windows newlines are accepted.
One row per exact Medication ID; codes must be unique ignoring case and cannot collide with another
permitted Medication ID. Unknown/duplicate headers, duplicate mappings, missing values and malformed
CSV fail visibly. Names are descriptive only; CSV mapping never performs fuzzy matching or potency
conversion. The separately verified repeat potency rule above uses exact permitted ERP identities.
Optional `drug_code` must be an active Item linked to the exact Medication and restricts that mapping
to that Item. Disabled/unsupported pasted medicines and invalid ERP mappings fail validation.

The permitted ERP catalog is the deduplicated union of pasted IDs, **Additional Permitted Medications**
and historical prescription IDs. The configured catalog limit (150 by default) applies to the combined union before disabled
historical medicines are excluded. **Enforced Medication Rules** always apply, including blocked medicines
and dosage/duration/item restrictions; a pasted formulation or prompt cannot override them. Conflicting
proposals fail validation. Additional/history-only medicines retain their ERP identifiers but have no
pasted formulation unless the team supplies one. The separate **Maximum Draft Medications** setting
limits prescription rows, not the catalog size.

Limits are 500,000 UTF-8 bytes for the pasted catalog, 200,000 UTF-8 bytes for prescribing instructions,
and 2,000,000 UTF-8 bytes for the serialized AI request. The existing 150,000-character normalized-history
limit also remains. Oversized inputs fail explicitly; no catalog or instructions are sliced. Provider
context-window limits can be smaller than these application limits; rejected requests fail visibly and
require adjusting the configured model or supplied content. The app sends the complete saved catalog
text and instructions, plus parsed mappings, ERP references and the configured patient history.

History includes all readable prior Patient Encounters in the configured window (including Order and
Followup), their clinical-note fields including `sr_investigations`, and all three prescription tables.
Separate **Lab Test** documents and **Observation** records with category `Laboratory` are included
as `investigations`, in addition to encounter notes. Normal, descriptive, organism and sensitivity result
rows include recorded values, units, reference ranges and comments. Laboratory Observations include
component records, their canonical `result_data` (including a recorded zero), typed text/select/boolean/date/time
results, units, reference and interpretation. The unused hidden numeric cache is excluded to avoid presenting
a default zero as a finding. Diagnostic Report is a grouping record; its underlying laboratory Observations
provide the results. Files attached to the selected encounters are read as described below.
Files attached only to separate laboratory/Observation documents remain indicators; attach those reports
to the encounter to include their file contents.

The existing history count applies independently to prior encounters and to the combined Lab Test/Observation
list (at most 100 each). Lab dates use `result_date`, then `date`, then creation; Observations use `time_of_result`,
then `posting_date`, then creation. All are restricted to the configured lookback through the encounter date.
Other patients, future, cancelled, rejected and entered-in-error results are excluded. Pending/unapproved
results remain explicitly labelled and generate a clinician-review warning. Count truncation is flagged;
remote responses are additionally restricted to the configured date window/count. Each request derives the patient from the authorized encounter. Remote endpoints must
still enforce the documented identity/source contract. A prior prescription is required.

Draft rows retain the exact Medication and Item IDs, Dosage (`Prescription Dosage`),
dosage form, duration, administration instructions and **Dispensing Unit**. The unit's existing
optional/required setting and exact permitted ERP UOM validation remain in force. Approval writes
`Drug Prescription.auto_pex_dispensing_uom`, master Strength and free-text directions in `comment`.
It does not read, validate or write a dispensing quantity. Old quantity columns are retained,
hidden and read-only for compatibility. Invoice scanning records the actual supplied quantity.

Legacy history remains stored unchanged. The AI receives quantity-free structured history and
`historical_prescription_candidates`, including the existing `auto_pex_dispensing_uom` alias.
These candidates describe past care, not instructions to repeat it. Old responses containing a
quantity are preserved as raw audit evidence; the prepared draft ignores that retired field.

A missing proposed drug code is completed only when the active medication's linked items, explicit
pasted mapping and enforced rules leave exactly one permitted code. The same rule repairs a proposed
code that exactly copies the Medication ID when that ID is not a permitted Item, such as BL-04.
Other nonblank invalid codes are rejected. Multiple permitted codes remain ambiguous. No dispensing quantity or unit is defaulted
from the medication, dosage, duration, form or the mere presence of a catalog entry. Planned packs
are handled separately through the form-specific Dosage rules above.

`REPEAT DONE` alone does not select a prescription. It produces **Needs Review** with no accepted
medicine rows and lists submitted reference choices. The reviewer can open the current encounter,
enter `Repeat prescription HLC-ENC-...` in its instructions, save and regenerate. Only one submitted
prescription in that patient's supplied history can be selected. Every continuation must belong to
the selected plan and cite it; regeneration cannot make a missing medicine valid by changing its citation.
Unsubmitted or unknown references are rejected. Existing stale drafts remain stale.

Preparation also reconciles detectable contradictions in global dose text and false missing-dispensing
messages against the medicine rows and saved optional-unit policy. Individual medicine directions,
unrelated clinical warnings and the raw provider response remain intact. Approval checks prose again,
so a conflicting global dose instruction cannot be introduced during review.

Read-only replay of the four reported drafts:
`env/bin/python apps/auto_pex/auto_pex/tests/replay_bharat_draft_issues_readonly.py` from the bench directory.
This applies local code to saved ERP draft snapshots, then tests explicitly mocked submitted-reference
choices. It does not regenerate live drafts, call a model or approve a prescription. An Item-code fix
does not bypass unrelated evidence errors in an old draft. Regression tests are in
`auto_pex/ai/test_live_draft_regressions.py` and `auto_pex/tests/test_repeat_review.cjs`.

Bharat acceptance mocks in `auto_pex/ai/test_bharat_acceptance.py` run the generation worker entry
point with real catalog construction: 150 candidates succeed; 151 fails before the provider call.
They also cover a blocked historical medicine with no Item and a registered-reviewer approval of
syrup/cream rows at 2/3 UNIT with no dispensing quantity, Prx Ready, duplicate-approval rejection
and no invoice access. The doctor identity and database are mocked; this is not staging login evidence.

`auto_pex/tests/replay_bharat_approval_attachments_readonly.py` checks live doctor-role prerequisites,
the configured approval status and attachment metadata. For the supported clinical PDF link it reads
real bytes locally and runs the mixed-attachment mock using PDF text extraction and a simulated
Payment Proof tag. It never changes the live tag or logs in as the doctor. An untagged payment image
with no matching payment-row reference is not automatically identifiable and must not be excluded
just because it is a screenshot. Real staging approval and AI report extraction remain separate checks.

Every permitted Medication must have at least one active linked Item whose stock UOM is selected in Allowed Item Units (`PCS` and `Nos` by default).
Blocked medicines are excluded before master/Item loading and the configured candidate limit. A blocked
historical-only medicine without an Item cannot stop an unrelated order. Historical source-potency
medicines omitted from the allowed list are also excluded; their old prescription evidence is retained.
Catalog construction fails before the AI request when a mapping is missing, disabled, or uses another
stock UOM; the restricted audit context lists the affected Medication IDs. Auto Pex sends only `PCS` and
`Nos` as dispensing choices. For each drug code it permits the Item's stock UOM and, when configured with
a positive Item conversion factor, the other approved unit. Validation checks the unit against the selected
drug code and reports the exact row, field, and allowed values. Unrelated global ERP UOM records such as
length, area, temperature, and volume units are never prescription choices.

Dispensing Quantity never prevents review or approval. Dispensing Unit follows its saved setting. Invalid supplied units, other schema,
source and catalog violations still fail validation. Clinical concerns still require clinician review.

The exact provider proposal, response ID and usage are saved before validation. Restricted
`context_json.proposal_validation` records the prepared proposal immediately before validation,
catalog-code adjustments, structured `{row, field, reason}` issues and the effective outcome.
Failure messages identify the same row and field without echoing rejected clinical values.
The synthetic regression exercises a Confirmed Repeat / Online / Order encounter with no reports,
35 previous encounters, 33 legacy prescription rows and a 111-medication catalog. It also checks
each required proposal field independently, optional-supply review, approval checks and a
preserved unit with retired quantity excluded. Its provider responses are mocked, not live AI output.

Every generated draft saves its complete instructions (including the application prompt), raw pasted
catalog, history and ERP catalog snapshots. Audit snapshots exclude credentials and cannot be edited
through the draft form. Configuration hashing includes both pasted fields. Approval rechecks configuration,
encounter and source history. Unchanged-save reuse also checks configuration and, for drafts with a history
snapshot, the history/catalog fingerprint. Pending jobs recheck freshness during generation. Old drafts
without the current prompt version must be regenerated; approved prescriptions remain protected.

#### Reading attached encounter reports

Before preparing a prescription draft, Auto Pex reads clinical reports attached to the current
encounter and the prior encounters selected by the history window/count. Both standard paperclip attachments
and Attach / Attach Image fields (including report child tables) are supported. Each source encounter and File
must be readable by the generation user. Files belonging to a different patient or an unrelated document
are rejected. Local uploads, the site's configured S3 bucket, and stored Interakt media URLs on
`interaktprodmediastorage.blob.core.windows.net` are supported. Other external hosts are rejected.
S3 uses the clinic uploader's `s3://<object-key>` convention or HTTPS URLs for the configured bucket,
with the existing `aws_s3_bucket`, `aws_s3_region`, `aws_s3_access_key_id` and
`aws_s3_secret_access_key` site configuration. Interakt reads preserve the stored signed query;
ERP/API credentials are never sent to media storage. Redirects are rejected. Downloads have byte and
timeout bounds; missing objects, expired links, access denial and incomplete downloads stop generation
and identify the clinical File ID and source encounter without logging signed URLs or credentials.
With remote history, only the current local encounter's attachments are available; a mandatory review warning
states that remote prior attachments were not read. Remote history cannot supply arbitrary file URLs.

Payment proofs in `enc_multi_payments`, the SR payment child doctypes and the known
`mmp_payment_proof`, `sr_payment_proof` and legacy `sr_pe_payment_proof` fields are excluded.
Sidebar files are also excluded when their field linkage or stored-object URL identifies them as payment proofs.
For legacy/sidebar copies that have lost their source linkage, set the File's **Auto Pex Attachment Purpose**
to **Payment Proof** after confirming its purpose; it will be excluded without reading or sending its bytes
to the model. **Clinical Report** keeps a clinical scan in scope even if it shares a payment reference.
An explicitly recorded Payment Proof purpose takes precedence over generic Attach fields. Otherwise,
an explicit clinical attachment reference takes precedence when a file serves both purposes. Filenames,
extensions, and image/document MIME labels are not used to classify purpose. Unknown sidebar files remain
in scope: a JPG may be a clinical scan, and an unrelated S3 payment upload does not identify a WhatsApp copy.
Payment proofs do not consume the clinical report limit; missing clinical reports still stop generation.
The context snapshot records readable excluded File IDs under `excluded_attachments`, including the
purpose/source reason. Exclusions are retained even if a subsequent clinical download fails.

Configuration is saved before history retrieval, and authorized context is saved before attachment
validation. Failed drafts retain the available snapshots plus a `failure` entry in context JSON containing
the stage, target encounter, error type and available source encounter/field/row/File IDs. Credentials,
attachment URLs and unknown exception response bodies are excluded from failure diagnostics.

The external-storage update uses prompt version `followup-v7-external-report-storage` and reader version
`encounter-reports-v3-external-storage-purpose`. Deploy the same app revision to web and worker processes and
restart both. Regenerate pending drafts after deployment; old failed drafts remain audit records.
Install the updated Python dependencies and run the normal site migration, whose `after_migrate` hook
creates the File purpose field. Existing files are not automatically reclassified. The saved configuration
records the configured catalog limit (150 by default) separately from the per-prescription medicine limit.

For acceptance, retain both historical attachments, classify the staff-confirmed payment File, then use
**Regenerate** as the original authorized reviewer. Check the new draft's `excluded_attachments` for the
payment File, `attached_reports` and `report_extractions` for the medical File, its response ID, and
**Needs Review** status. Generation must not populate encounter prescription rows; clinician approval
remains a separate action. An unsuccessful read must name the clinical File and storage failure reason.
Tests use synthetic files and mocked AI responses. A browser or web-process download alone does not
prove background-worker access; verify the regenerated draft on the destination worker after deployment.

PDFs (including scanned PDFs), JPEG, PNG and WebP images use the configured model through the
[Responses PDF input](https://developers.openai.com/api/docs/guides/file-inputs) and
[image input](https://developers.openai.com/api/docs/guides/images-vision) APIs. The model must support
both vision/file inputs and Structured Outputs. Each file requires an additional extraction request before
the prescription request, adding model usage and processing time. The background job allows up to
three hours for a maximum-size batch with retries; individual request timeouts still follow settings. Requests use inline file data and
`store: false`; there is no separate Files API upload or public download link. As above, `store: false`
does not itself eliminate provider retention. Extracted text is instructed to omit patient identifiers,
but the original report is sent intact and AI redaction is not guaranteed.

The reader preserves dates, values, units, reference ranges, impressions and clinical comments page by page.
Report text is untrusted clinical data, never prescribing instructions. Every page must be returned in order.
Unreadable clinical content, missing pages, incomplete responses, encrypted PDFs, unsupported/damaged files,
permission failures and excessive input sizes stop generation before a prescription request. No report is
silently skipped or truncated. Configurable defaults: 20 files, 10 MiB per file, 40 MiB total; 20 pages per PDF,
100 pages total. Fixed safety limits: single-frame images up to 25 million pixels; extracted text up to 120,000 UTF-8 bytes per
report, also subject to the existing 150,000-character combined context limit. Reduce the history range or
supply clearer/smaller files if limits are exceeded. Office documents need to be exported to PDF.

The draft review shows each filename/source and extracted page text, including unreadable/partial output
when extraction failed. Extraction prompt/version, model, response IDs and usage are retained in restricted
audit snapshots. File bytes/base64 are not saved in draft snapshots. The prescription model receives the
extracted text with `File:NAME` source IDs, alongside encounter history and laboratory results. A report
review warning requires the clinician to compare values, units, dates and patient identity with the originals
and document resolution before approval. AI extraction is not a guarantee of clinical or transcription accuracy.

Freshness checks hash actual file bytes and references, detecting added, removed, replaced or relinked files.
Checks run again after extraction, after drafting, on draft reuse and before approval. Approval locks File
records as well as local clinical sources; out-of-band filesystem writes cannot be transactionally locked.
Changing a report requires regeneration; existing pending drafts from the older prompt version also require
regeneration. Automatic generation remains controlled by the existing settings.

#### Laboratory history API extension

Remote history adapters must now return `investigations` (use `[]` when none) and should return
`investigations_truncated`. An adapter omitting the section fails visibly rather than silently leaving
lab results out. Each record requires its own `patient_id`, checked against the current encounter and
removed before model input. Example source (all content below is synthetic):

```json
{
  "id": "Lab Test:LAB-EXAMPLE",
  "doctype": "Lab Test",
  "name": "LAB-EXAMPLE",
  "patient_id": "EXACT-LOCAL-PATIENT-ID",
  "date": "2026-09-30",
  "modified": "2026-09-30 10:00:00",
  "docstatus": 1,
  "status": "Approved",
  "details": {
    "lab_test_name": "Synthetic panel",
    "normal_test_items": [{
      "lab_test_event": "Synthetic analyte",
      "result_value": "Recorded value",
      "lab_test_uom": "Recorded unit",
      "normal_range": "Recorded reference range"
    }]
  }
}
```

Observation source IDs use `Observation:NAME`; details must include
`observation_category: "Laboratory"` and Boolean `attachment_present`. Allowed clinical fields and result
tables are defined in `auto_pex/ai/investigations.py`; arbitrary extra fields and attachment URLs are never
forwarded. Each result table supports up to 1,000 rows, subject to the existing total-history size limit;
oversize inputs fail without slicing result rows. The model can cite these source IDs. Saved snapshots,
unchanged-save reuse and approval freshness checks include the result values and statuses, so even a child-row
correction without a changed parent timestamp invalidates the draft. Local source parents are locked during
approval and snapshot access requires read access to those local records. Local generation users need read
permissions for Lab Test and Observation in addition to the existing healthcare records. Remote access remains
subject to the configured service account and the existing remote transaction boundary. The prompt-version
change invalidates drafts generated before laboratory support; regenerate pending drafts.

### Installation

You can install this app using the [bench](https://github.com/frappe/bench) CLI:

```bash
cd $PATH_TO_YOUR_BENCH
bench get-app $URL_OF_THIS_REPO --branch develop
bench install-app auto_pex
```

### Contributing

Local repeat-review verification (from this app directory):

```bash
../../env/bin/python -m unittest discover -s auto_pex/ai -p 'test_*.py'
node --test auto_pex/tests/test_repeat_review.cjs
node --test auto_pex/tests/test_settings_form.cjs
../../env/bin/python auto_pex/tests/fixtures/auto_pex_mock_2026-12-01.py
```

The supplied de-identified fixture and repaired standalone mock are retained in
`auto_pex/tests/fixtures`. The standalone mock tests its independent checker; the application
suite separately tests generation validation, approval revalidation and the review renderer.
The local site integration smoke test uses synthetic records and rolls them back:

```bash
bench --site YOUR_LOCAL_SITE execute auto_pex.ai.test_site_integration.run
bench --site YOUR_LOCAL_SITE execute auto_pex.ai.test_print_site_integration.run
```

These checks make no real model calls and do not establish deployed background-worker,
clinician approval or print acceptance. This update was prepared locally; it does not deploy
files to Bharat ERP, enable automatic generation, or install clinic pack rules.

The optional Bharat verification script performs only authenticated GET requests and runs
the saved proposal and a synthetic repeat/quantity override through the local validators:

```bash
# From frappe-bench; reads the existing Bharat section of .env.local without printing its token.
env/bin/python apps/auto_pex/auto_pex/tests/replay_bharat_readonly.py
```

It checks failed drafts, the baseline encounter, linked Items and dosage schedules. It does
not save raw clinical snapshots, call a model, regenerate a live draft, or apply a prescription.
Its positive mock counts are software-test values, not installed prescribing defaults.
The summarized local verification is recorded in `auto_pex/tests/verification_2026-12-02.json`.

This app uses `pre-commit` for code formatting and linting. Please [install pre-commit](https://pre-commit.com/#installation) and enable it for this repository:

```bash
cd apps/auto_pex
pre-commit install
```

Pre-commit is configured to use the following tools for checking and formatting your code:

- ruff
- eslint
- prettier
- pyupgrade

### License

mit


### Editable operational settings

Auto Pex AI Settings now includes collapsible sections for catalog/report limits, allowed Item units,
eligible encounter route, payment attachment mappings, and print/background processing. Existing
prescription form rules, potency policy, review/approval checks and invoice behavior are unchanged.

| Setting | Installation default | Accepted range / choices |
| --- | --- | --- |
| Maximum Catalog Medicines | 150 | 1–1,000; distinct from Maximum Draft Medications |
| Maximum Report Files | 20 | 1–100 |
| Maximum Report Size per File | 10 MiB | 1–50 MiB |
| Maximum Total Report Size | 40 MiB | 1–200 MiB; at least the per-file limit |
| Maximum Pages per PDF | 20 | 1–100 |
| Maximum Total Report Pages | 100 | 1–500; at least the per-PDF limit |
| Allowed Item Units | PCS, Nos | UOM selector table; active linked Item and positive conversion remain required |
| Encounter route | Order / Online / Repeat | Encounter type/place dropdowns use Patient Encounter metadata; sales type links to SR Sales Type |
| Payment Attachment Mappings | Existing payment fields, table and child DocTypes | Mapping type dropdown plus exact field/DocType name; no filename guessing |
| Prescription Print Format | Bharat Patient Encounter | Compatible custom Patient Encounter format for the explicit directions-maintenance command |
| Background Generation Timeout | 10,800 seconds | 60–21,600 seconds; newly queued jobs |

Saving settings never applies a print-template patch or changes ERP print defaults. The maintenance
helper refuses incompatible HTML. Explicit Clinical Report classification overrides an inferred
payment field; explicit Payment Proof files remain excluded. Removing payment mappings is an
intentional change to classification, not permission to access files from another patient.

All effective operational choices are included in draft configuration audits and settings fingerprints.
Changing them requires pending drafts to be regenerated. Configured resource limits reject excess
data instead of silently trimming it; fixed request, extraction-text, image-size and storage-security
limits still apply. Raising a limit does not guarantee that a model can process the larger payload.

Deployment: migrate the target site and restart its web/worker processes after updating the app.
The post-model-sync `add_operational_policy` patch seeds defaults once, preserves existing choices,
and never creates or modifies Medication, Item, prescription or invoice records. Unit Defaults now
uses a UOM Link selector instead of the former PCS/Nos Select; legacy UOM casing is reconciled to the
configured canonical units. Settings require existing UOM and sales-type masters on the target site.

Local verification for this change: 279 Python tests and 17 JavaScript tests passed. Coverage includes
configured catalog limits exercised through the actual worker,
configured attachment count/size/page rejection, payment mapping precedence, linked Item/UOM checks,
route-controlled buttons, queue timeout, settings audit/staleness, and rollback-only settings-save,
migration-idempotence and print-render checks. A read-only Bharat replay passed 33 worker/approval/
prescription-row print mocks using live masters (20 GETs, zero remote writes and zero model calls).
This replay does not establish live AI behavior or a real clinician approval. Bharat still had no
saved Oil rule and still needed its print-directions update at the time of this check.

### Lightweight draft storage and review

Drafts now keep prescription rows, review decisions and small references to their evidence.
The six large audit fields (clinical context, catalog, configuration, encounter input, original
AI response and usage) move to immutable **Auto Pex AI Audit Snapshot** records in the same
database. Evidence remains JSON internally, but is gzip-compressed, base64-encoded and checked
against its original SHA-256 hash. The exact original text is recoverable. Identical catalogs
and configurations are shared across drafts; patient evidence is deduplicated only within the
same patient. No evidence is deleted or sent to an external storage service.

Opening a draft loads the current order, comparison prescription, proposed rows and findings.
**Load full history and reports** loads the remaining clinical history when requested.
**View audit details** loads one selected evidence field. **View audit events** pages through
20 events at a time and allows inspection of original events or before/after evidence. These
responses stay outside the editable form document and are not sent back during ordinary saves.
Failed or stale initial evidence loads do not expose approval controls.

New Version records retain clinician changes and snapshot references instead of copying large
JSON blobs. Legacy Version data can be compressed without losing its original content. Small
immutable source indexes preserve access checks for current and historical evidence. The list
permission query batches these indexes and reuses permission checks within that request; it
still evaluates candidate drafts, but no longer loads large contexts for converted records.
Audit endpoints recheck draft/source access on every request. Snapshots and source indexes have
no ordinary user access through their DocTypes.

Medicine rules, repeat/potency handling, source validation, clinician approval, prescription
printing and invoice scanning are unchanged. No Medication, Item or historical prescription
master data is migrated. Dispensing Quantity remains excluded from the active workflow.

Deployment and existing-data conversion are separate steps. After updating the app, run the
normal site migration to create the two storage DocTypes and draft reference fields, then
restart web/worker processes. New saves use compressed storage automatically. Convert existing
drafts in bounded batches using these commands on the **intended site**:

```bash
bench --site YOUR_SITE execute auto_pex.ai.audit_migration.migrate --kwargs '{"limit":50,"dry_run":true}'
bench --site YOUR_SITE execute auto_pex.ai.audit_migration.migrate --kwargs '{"limit":50,"dry_run":false}'
```

Repeat the second command until `candidates` is zero; inspect any reported errors before
continuing. Each draft is locked and verified independently. A failed draft conversion rolls
back without discarding evidence. Queued/Generating drafts are skipped; revisit them after
their jobs finish. IDs, timestamps, status, medicine rows and validation fingerprints are
preserved. Optional `draft_names` restricts a batch to selected IDs. Conversion is an explicit
Administrator maintenance operation, not a browser endpoint or automatic deployment patch.

Before rolling back application code, pause generation and edits and restore the inline data
with `auto_pex.ai.audit_migration.restore`, using the same limit/dry_run/draft_names arguments.
Repeat until no converted candidates remain, and ensure active jobs have finished first.
Restore also reinstates original archived Version data. Snapshots and indexes remain retained;
the optimized application would compact a restored draft again on its next normal save.

Local verification: 286 Python tests and 21 JavaScript tests passed, plus transactional site
checks for snapshot integrity, deduplication, reviewer saves, compact Versions, byte-exact
migration/restore, failed-migration rollback and preserved source permissions. Synthetic site
fixtures are rolled back. These tests do not establish production page latency or savings;
actual reduction depends on content and repetition. Freed database space may be reused without
immediately shrinking database files on disk. This implementation does not delete old drafts,
apply a retention policy, or modify Bharat's production data.

The read-only Bharat replay was also rerun: 33 local worker/approval/print mocks passed using
live masters, with 20 GET requests, zero remote writes and zero model calls. Bharat still needs
its saved Oil form rule and print-directions update; the replay supplies these only inside mocks.

```bash
bench --site YOUR_LOCAL_SITE execute auto_pex.ai.test_audit_site_integration.run
node --test auto_pex/tests/test_audit_loading.cjs
```
