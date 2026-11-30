"""Database-free regression tests for Auto PEX during payment saves."""
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from auto_pex.api import encounter_hooks as hooks
from auto_pex.api import mapping as selector


class Encounter(SimpleNamespace):
    def get(self, key):
        return getattr(self, key, None)

    def set(self, key, value):
        setattr(self, key, value)

    def is_new(self):
        return False

    def append(self, key, values):
        row = SimpleNamespace(**values)
        getattr(self, key).append(row)
        return row


class PaymentAutoPexTests(TestCase):
    def setUp(self):
        self.doc = Encounter(
            name="ENC-PAYMENT-TEST", flags=SimpleNamespace(auto_pex_raise_on_error=True),
            sr_encounter_status="Payment Approval", sr_encounter_type="Order",
            sr_sales_type="Fresh", sr_pe_order_items=[{"sr_item_code": "ITEM-1"}],
            drug_prescription=[], sr_homeopathy_drug_prescription=[],
            sr_allopathy_drug_prescription=[],
        )
        self.mapping = {
            "medication_template": "TEMPLATE-1", "encounter_type": "Order",
            "sales_type": "Fresh", "encounter_status": "Payment Approval",
            "set_encounter_status": "Prx Ready",
        }
        template = Encounter(sr_medications=[Encounter(**{
            "sr_medication_class": "Homeopathic Medicine", "sr_medication": "MED-1",
        })])
        self.fake = SimpleNamespace(
            db=SimpleNamespace(get_value=Mock(return_value=self.mapping), exists=Mock(return_value=True)),
            logger=Mock(),
            get_meta=Mock(return_value=SimpleNamespace(has_field=lambda field: True)),
            get_doc=Mock(return_value=template), log_error=Mock(),
            get_traceback=lambda: "test traceback", DoesNotExistError=LookupError,
        )
        self.patch_frappe = patch.object(hooks, "frappe", self.fake)
        self.patch_protection = patch("auto_pex.ai.workflow.protects_prescription", return_value=False)
        self.patch_frappe.start()
        mapping_patch = patch.object(selector, "frappe", self.fake)
        mapping_patch.start()
        self.addCleanup(mapping_patch.stop)
        self.protection = self.patch_protection.start()
        self.addCleanup(self.patch_frappe.stop)
        self.addCleanup(self.patch_protection.stop)

    def test_payment_status_creates_prescription_and_advances_once(self):
        hooks.apply_auto_pex_mapping(self.doc)
        self.assertEqual(self.doc.sr_encounter_status, "Prx Ready")
        self.assertEqual(self.doc.sr_homeopathy_drug_prescription[0].medication, "MED-1")
        hooks.apply_auto_pex_mapping(self.doc)
        self.assertEqual(len(self.doc.sr_homeopathy_drug_prescription), 1)
        self.fake.get_doc.assert_called_once_with("SR Medication Template", "TEMPLATE-1")

    def test_ineligible_sales_type_does_not_prescribe_or_advance(self):
        self.doc.sr_sales_type = "Follow Up"
        hooks.apply_auto_pex_mapping(self.doc)
        self.assertEqual(self.doc.sr_encounter_status, "Payment Approval")
        self.assertEqual(self.doc.sr_homeopathy_drug_prescription, [])
        self.fake.get_doc.assert_not_called()

    def test_ai_prescription_protection_is_preserved(self):
        self.protection.return_value = True
        hooks.apply_auto_pex_mapping(self.doc)
        self.fake.db.get_value.assert_not_called()

    def test_payment_mapping_failure_is_logged_and_raised(self):
        self.fake.db.get_value.side_effect = RuntimeError("mapping unavailable")
        with self.assertRaisesRegex(RuntimeError, "mapping unavailable"):
            hooks.apply_auto_pex_mapping(self.doc)
        self.assertIn(self.doc.name, self.fake.log_error.call_args.args[0])

    def test_missing_template_cannot_advance_payment_transition(self):
        self.fake.get_doc.side_effect = LookupError("missing template")
        with self.assertRaisesRegex(LookupError, "missing template"):
            hooks.apply_auto_pex_mapping(self.doc)
        self.assertEqual(self.doc.sr_encounter_status, "Payment Approval")
        self.assertIn(self.doc.name, self.fake.log_error.call_args.args[0])

    def test_manual_save_keeps_legacy_nonfatal_error_behavior(self):
        self.doc.flags = SimpleNamespace()
        self.fake.db.get_value.side_effect = RuntimeError("mapping unavailable")
        hooks.apply_auto_pex_mapping(self.doc)
        self.assertIn(self.doc.name, self.fake.log_error.call_args.args[0])


class TemplateAutoPexTests(PaymentAutoPexTests):
    def configure_template(self, policy=selector.EXACT):
        self.doc.item_group_template = "IGT-26-00001"
        self.doc.sr_pe_order_items = [
            {"sr_item_code": "ITEM-1", "sr_item_qty": 1},
            {"sr_item_code": "ITEM-2", "sr_item_qty": 2},
        ]
        self.mapping.update(name="MAP-TEMPLATE", template_item_validation=policy)
        self.group_template = Encounter(is_active=1, items=[
            {"item_code": "ITEM-2", "qty": 2}, {"item_code": "ITEM-1", "qty": 1},
        ])
        medication_template = self.fake.get_doc.return_value
        self.fake.get_doc.side_effect = lambda dt, name: (
            self.group_template if dt == "Item Group Template" else medication_template
        )

    def test_exact_template_advances_and_populates_once(self):
        self.configure_template()
        hooks.apply_auto_pex_mapping(self.doc)
        self.assertEqual(self.doc.sr_encounter_status, "Prx Ready")
        self.assertEqual(len(self.doc.sr_homeopathy_drug_prescription), 1)
        self.assertEqual(self.doc.flags.auto_pex_result["mapping"], "MAP-TEMPLATE")
        filters = self.fake.db.get_value.call_args.args[1]
        self.assertEqual(filters["mapping_type"], "Item Group Template")
        self.assertNotIn("item", filters)
        hooks.apply_auto_pex_mapping(self.doc)
        self.assertEqual(len(self.doc.sr_homeopathy_drug_prescription), 1)

    def test_exact_mismatch_does_not_advance(self):
        self.configure_template()
        self.doc.sr_pe_order_items.pop()
        hooks.apply_auto_pex_mapping(self.doc)
        self.assertEqual(self.doc.sr_encounter_status, "Payment Approval")
        self.assertIn("differ", self.doc.flags.auto_pex_result["reason"])

    def test_selected_template_allows_customized_contents(self):
        self.configure_template(selector.SELECTED)
        self.doc.sr_pe_order_items.pop()
        hooks.apply_auto_pex_mapping(self.doc)
        self.assertEqual(self.doc.sr_encounter_status, "Prx Ready")

    def test_selected_template_still_requires_nonempty_order(self):
        self.configure_template(selector.SELECTED)
        self.doc.sr_pe_order_items = []
        hooks.apply_auto_pex_mapping(self.doc)
        self.assertEqual(self.doc.sr_encounter_status, "Payment Approval")

    def test_missing_template_mapping_never_falls_back_to_item(self):
        self.configure_template()
        self.doc.sr_pe_order_items.pop()
        self.fake.db.get_value.return_value = None
        hooks.apply_auto_pex_mapping(self.doc)
        self.fake.db.get_value.assert_called_once()
        self.assertEqual(self.doc.sr_encounter_status, "Payment Approval")

    def test_inactive_template_skips(self):
        self.configure_template()
        self.group_template.is_active = 0
        hooks.apply_auto_pex_mapping(self.doc)
        self.assertIn("inactive", self.doc.flags.auto_pex_result["reason"])

    def test_missing_template_doctype_skips(self):
        self.configure_template()
        self.fake.db.exists.return_value = False
        hooks.apply_auto_pex_mapping(self.doc)
        self.assertIn("not installed", self.doc.flags.auto_pex_result["reason"])

    def test_submitted_encounter_is_untouched(self):
        self.doc.docstatus = 1
        hooks.apply_auto_pex_mapping(self.doc)
        self.fake.db.get_value.assert_not_called()

    def test_multiple_rows_without_template_keep_legacy_skip(self):
        self.doc.sr_pe_order_items.append({"sr_item_code": "ITEM-2"})
        hooks.apply_auto_pex_mapping(self.doc)
        self.fake.db.get_value.assert_not_called()

    def test_split_rows_compare_aggregated_quantities(self):
        self.configure_template()
        self.doc.sr_pe_order_items = [
            {"sr_item_code": "ITEM-1", "sr_item_qty": 1},
            {"sr_item_code": "ITEM-2", "sr_item_qty": "0.5"},
            {"sr_item_code": "ITEM-2", "sr_item_qty": "1.5"},
        ]
        hooks.apply_auto_pex_mapping(self.doc)
        self.assertEqual(self.doc.sr_encounter_status, "Prx Ready")

    def test_invalid_quantities_are_rejected(self):
        self.configure_template()
        for qty in (0, -1, None, "NaN", "Infinity", "invalid"):
            with self.subTest(qty=qty):
                self.doc.sr_pe_order_items[0]["sr_item_qty"] = qty
                self.assertTrue(selector.validate_template_contents(self.doc, self.mapping))
