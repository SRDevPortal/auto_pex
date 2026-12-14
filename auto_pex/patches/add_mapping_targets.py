"""Preserve existing mapping names and settings while backfilling typed targets."""
import frappe

from auto_pex.api.mapping import target_key


def execute():
    for row in frappe.get_all("Auto Pex Item Mapping", fields=["name", "item", "mapping_type", "item_group_template"]):
        kind = row.mapping_type or "Item"
        target = row.item if kind == "Item" else row.item_group_template
        if not target:
            raise ValueError(f"Auto PEX mapping {row.name} has no {kind} target")
        frappe.db.set_value("Auto Pex Item Mapping", row.name, {
            "mapping_type": kind,
            "target_key": target_key(kind, target),
            "mapping_title": f"{kind}: {target}",
        }, update_modified=False)
