"""Select one Auto PEX mapping without mixing item and template prescriptions."""
from collections import defaultdict
from decimal import Decimal, InvalidOperation
from hashlib import sha256

import frappe

EXACT = "Exact items and quantities"
SELECTED = "Selected template"
MAPPING_FIELDS = [
    "name", "medication_template", "ayurvedic_practitioner", "homeopathic_practitioner",
    "allopathic_practitioner", "healthcare_practitioner", "diet_chart", "encounter_type",
    "sales_type", "encounter_status", "set_encounter_status", "template_item_validation",
]


def target_key(kind, target):
    return sha256(f"{kind}\0{target}".encode()).hexdigest()


def validate_target(doc):
    kind = doc.get("mapping_type") or "Item"
    item, template = doc.get("item"), doc.get("item_group_template")
    if kind not in ("Item", "Item Group Template"):
        frappe.throw("Mapping Type must be Item or Item Group Template")
    target = item if kind == "Item" else template
    if not target or (template if kind == "Item" else item):
        frappe.throw("Select exactly one target matching Mapping Type")
    if kind == "Item Group Template":
        if not frappe.db.exists("DocType", kind):
            frappe.throw("Item Group Template is not installed on this site")
        if not frappe.db.exists(kind, target):
            frappe.throw("The selected Item Group Template does not exist")
        if (doc.get("template_item_validation") or EXACT) not in (EXACT, SELECTED):
            frappe.throw("Invalid Template Item Validation policy")
    return kind, target


def item_code(row):
    return row.get("sr_item_code") or row.get("item_code") or ""


def resolve_mapping(doc):
    """Return mapping and skip reason. Never fall back from a selected template."""
    template = doc.get("item_group_template")
    rows = doc.get("sr_pe_order_items") or []
    if template:
        filters = {"mapping_type": "Item Group Template", "item_group_template": template, "is_active": 1}
    else:
        if len(rows) != 1:
            return None, "Item mapping requires exactly one order row"
        code = item_code(rows[0])
        if not code:
            return None, "Order row has no item code"
        filters = {"mapping_type": "Item", "item": code, "is_active": 1}
    mapping = frappe.db.get_value("Auto Pex Item Mapping", filters, MAPPING_FIELDS, as_dict=True)
    return mapping, "" if mapping else "No active mapping for selected target"


def _quantities(rows, code_field, qty_field):
    totals = defaultdict(Decimal)
    for row in rows:
        code = row.get(code_field)
        if code_field == "sr_item_code":
            code = item_code(row)
        try:
            qty = Decimal(str(row.get(qty_field)))
        except (InvalidOperation, TypeError, ValueError):
            return None
        if not code or not qty.is_finite() or qty <= 0:
            return None
        totals[code] += qty
    return dict(totals) if totals else None


def validate_template_contents(doc, mapping):
    template_name = doc.get("item_group_template")
    if not template_name:
        return ""
    if not frappe.db.exists("DocType", "Item Group Template"):
        return "Item Group Template is not installed"
    if not frappe.db.exists("Item Group Template", template_name):
        return "Selected Item Group Template no longer exists"
    template = frappe.get_doc("Item Group Template", template_name)
    if not template.get("is_active"):
        return "Selected Item Group Template is inactive"
    actual = _quantities(doc.get("sr_pe_order_items") or [], "sr_item_code", "sr_item_qty")
    if actual is None:
        return "Order must contain valid items with positive quantities"
    policy = mapping.get("template_item_validation") or EXACT
    if policy == SELECTED:
        return ""
    if policy != EXACT:
        return "Unknown template item validation policy"
    expected = _quantities(template.get("items") or [], "item_code", "qty")
    if expected is None or actual != expected:
        return "Order items or quantities differ from selected Item Group Template"
    return ""


def record_result(doc, outcome, reason="", mapping=None):
    result = {"encounter": doc.name, "outcome": outcome, "reason": reason,
              "mapping": mapping.get("name") if mapping else None}
    doc.flags.auto_pex_result = result
    # Diagnostic logging does not save the encounter or trigger recursive hooks.
    logger = frappe.logger("auto_pex", allow_site=True)
    logger.setLevel("INFO")
    logger.info(result)
