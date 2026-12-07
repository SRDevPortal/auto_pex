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
   150 entries. Larger catalogs fail explicitly rather than being truncated.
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
     custom base prompts, and server validation still applies.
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
   - **Quantity Defaults** is an editable table: Medication, Linked Item, Duration, Count and Unit.

   The optional clinic guidance fields are appended to every prescription request and saved verbatim in
   its audit snapshot. Blank fields retain the existing behavior. All prompt fields combined have
   a 200,000-byte UTF-8 limit; oversized instructions fail instead of being truncated. Prompt
   preferences cannot bypass source, medicine, Item, dosage or unit validation. Use the table
   for exact count enforcement; prose alone does not create a deterministic pack rule.

   Each quantity row requires a positive whole count, a linked active Item and an allowed PCS/Nos
   unit. The medicine must already be permitted by the catalog/history. Clear current quantity
   overrides take precedence for that medicine; other rows retain their defaults. Editing a prompt
   or table row invalidates pending drafts through the configuration hash: save, then regenerate.
   Existing approved prescriptions are unchanged. No clinic counts are installed automatically.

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

For explicit once/twice/three/four-times-daily directions, validation checks the selected
ERP dosage definition has a usable schedule with the matching number of administrations.
This bounded check does not interpret arbitrary regimens or choose a replacement dosage.
Unchanged repeats also preserve baseline dosage, form and directions. Free-text directions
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

For deterministic pack-count enforcement, use the **Quantity Defaults** table in settings.
Existing `repeat_dispensing` entries in **Enforced Medication Rules** JSON remain supported;
do not duplicate the same Medication/Item/duration in both places. To move a legacy count rule
to the table, remove its `repeat_dispensing` entry while preserving other restrictions, then
add its equivalent table row and save together. Duplicate rules fail visibly. Each entry
uses an exact Medication, linked Item and duration; it applies only to an unambiguous
unchanged repeat. For example, this represents the approved two-pack monthly rule for
ED-10 when these exact identifiers and PCS are permitted on the target site:

```json
{
  "ED-10 (SYRUP) 125ML": {
    "repeat_dispensing": [
      {
        "drug_code": "ED-10 (SYRUP) 125ML",
        "period": "30 Day",
        "dispensing_quantity": 2,
        "dispensing_uom": "PCS"
      }
    ]
  }
}
```

Configure the corresponding exact Item/duration entries for other approved products
(such as the one-pack monthly drops). No quantity is inferred from bottle volume, product
name or old blank supply fields. These rules do not change existing prescriptions or
automatically install defaults into a site's settings. Prose-only quantity guidance still
goes to the model but is not deterministic enforcement. Other durations and order intents
need their own approved workflow; explicit changes/counts are never silently overwritten
by a repeat default. PCS/Nos pack counts must be whole positive numbers.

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

The resolved current count overrides `repeat_dispensing` for that medicine only. Other
medicines retain their configured rules, and the prescription's medicine list, dosage,
form and directions remain protected. Each override retains its instruction source in
`proposal_validation.repeat_baseline.quantity_overrides`; the row must cite both its
prescription baseline and a supporting current instruction. Generation, edits and approval
validate the same count. Old history and other clinical fields are not quantity orders.
Regenerate pending drafts after this prompt-policy update (`followup-v13-settings-prompts-quantities`).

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
CSV fail visibly. Names are descriptive only; no fuzzy mapping, potency conversion or substitution occurs.
Optional `drug_code` must be an active Item linked to the exact Medication and restricts that mapping
to that Item. Disabled/unsupported pasted medicines and invalid ERP mappings fail validation.

The permitted ERP catalog is the deduplicated union of pasted IDs, **Additional Permitted Medications**
and historical prescription IDs. The 150-medicine limit applies to the combined union before disabled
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

Draft rows retain the exact Medication and Item IDs, dosage/frequency schedule (`Prescription Dosage`),
dosage form, duration, administration instructions, and **Dispensing Quantity / Unit**. Quantity must be
positive and finite, and unit must be an exact ERP UOM. On approval these are stored as
`Drug Prescription.auto_pex_dispensing_quantity` and `auto_pex_dispensing_uom` on all three medication-class
tables. They are separate from dosage and medication strength. Free-text administration instructions go
into `Drug Prescription.comment`; `sr_drug_instruction` is a Link and is not populated with arbitrary text.
This change does not submit the encounter or create dispensing/billing orders.

Legacy prescriptions may have no drug code, a blank dispensing unit and a default quantity of zero.
The provider receives `historical_prescription_candidates` with explicit aliases from
`auto_pex_dispensing_uom` / `auto_pex_dispensing_quantity` to `dispensing_uom` / `dispensing_quantity`.
Blank, zero, negative or invalid historical supply values are marked unresolved. The original history
is preserved. These candidates describe past care, not instructions to repeat it.

A missing proposed drug code is completed only when the active medication's linked items, explicit
pasted mapping and enforced rules leave exactly one permitted code. Existing nonblank codes are checked,
not replaced. Multiple permitted codes remain ambiguous. No dispensing quantity or unit is defaulted
from the medication, dosage, duration, form or the mere presence of a catalog entry. Supply must be
supported by the current instructions or approved prescribing guidance; prose remains model guidance,
not a deterministic calculation engine.

Every permitted Medication must have at least one active linked Item whose stock UOM is `PCS` or `Nos`.
Catalog construction fails before the AI request when a mapping is missing, disabled, or uses another
stock UOM; the restricted audit context lists the affected Medication IDs. Auto Pex sends only `PCS` and
`Nos` as dispensing choices. For each drug code it permits the Item's stock UOM and, when configured with
a positive Item conversion factor, the other approved unit. Validation checks the unit against the selected
drug code and reports the exact row, field, and allowed values. Unrelated global ERP UOM records such as
length, area, temperature, and volume units are never prescription choices.

If an otherwise valid proposal has unresolved dispensing fields, the result is **Needs Review** with
the row number and exact field names, no accepted medication rows, and no encounter-status change.
The reviewer records the approved total quantity and unit in current encounter notes or prescribing
constraints and regenerates, or prescribes manually. Checking concerns reviewed cannot make this
unable-to-draft result approvable. Other schema, source or catalog violations still fail validation.

The exact provider proposal, response ID and usage are saved before validation. Restricted
`context_json.proposal_validation` records the prepared proposal immediately before validation,
catalog-code adjustments, structured `{row, field, reason}` issues and the effective outcome.
Failure messages identify the same row and field without echoing rejected clinical values.
The synthetic regression exercises a Confirmed Repeat / Online / Order encounter with no reports,
35 previous encounters, 33 legacy prescription rows and a 111-medication catalog. It also checks
each required proposal field independently, unresolved-supply review, approval blocking and a
valid explicitly supplied quantity. Its provider responses are mocked, not live AI output.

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
records the shared 150-medicine catalog limit separately from the per-prescription medicine limit.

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
silently skipped or truncated. Supported bounds: 20 files, 10 MiB per file, 40 MiB total; 20 pages per PDF,
100 pages total; single-frame images up to 25 million pixels; extracted text up to 120,000 UTF-8 bytes per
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
