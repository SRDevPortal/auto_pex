"""Database-free regression tests for Auto PEX during payment saves."""
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from auto_pex.api import encounter_hooks as hooks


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
            db=SimpleNamespace(get_value=Mock(return_value=self.mapping)),
            get_meta=Mock(return_value=SimpleNamespace(has_field=lambda field: True)),
            get_doc=Mock(return_value=template), log_error=Mock(),
            get_traceback=lambda: "test traceback", DoesNotExistError=LookupError,
        )
        self.patch_frappe = patch.object(hooks, "frappe", self.fake)
        self.patch_protection = patch("auto_pex.ai.workflow.protects_prescription", return_value=False)
        self.patch_frappe.start()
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
