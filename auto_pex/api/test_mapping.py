"""Validation and migration checks without a site or database writes."""
import json
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from auto_pex.api import mapping
from auto_pex.api.test_encounter_hooks import Encounter
from auto_pex.patches import add_mapping_targets
from auto_pex.auto_pex.doctype.auto_pex_item_mapping import auto_pex_item_mapping as controller


class MappingValidationTests(TestCase):
    def setUp(self):
        self.fake = SimpleNamespace(
            db=SimpleNamespace(exists=Mock(return_value=True), get_value=Mock(return_value=None)),
            throw=lambda message: (_ for _ in ()).throw(ValueError(message)),
        )
        self.doc = Encounter(name="MAP-1", mapping_type="Item", item="ITEM-1",
                             item_group_template=None, template_item_validation=None)
        for module in (mapping, controller):
            patcher = patch.object(module, "frappe", self.fake)
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = patch.object(controller, "_", lambda value: value)
        patcher.start()
        self.addCleanup(patcher.stop)

    def validate(self):
        controller.AutoPexItemMapping.validate_mapping_target(self.doc)

    def test_legacy_item_defaults_and_name_preserved(self):
        self.doc.mapping_type = None
        self.validate()
        self.assertEqual(self.doc.mapping_type, "Item")
        self.assertEqual(self.doc.name, "MAP-1")
        self.assertEqual(self.doc.target_key, mapping.target_key("Item", "ITEM-1"))
        self.fake.db.exists.assert_not_called()

    def test_template_target_gets_default_policy_and_null_item(self):
        self.doc.mapping_type = "Item Group Template"
        self.doc.item = ""
        self.doc.item_group_template = "IGT-1"
        self.validate()
        self.assertIsNone(self.doc.item)
        self.assertEqual(self.doc.template_item_validation, mapping.EXACT)

    def test_missing_or_conflicting_targets_rejected(self):
        for item, template in ((None, None), ("ITEM-1", "IGT-1"), (None, "IGT-1")):
            with self.subTest(item=item, template=template):
                self.doc.item, self.doc.item_group_template = item, template
                with self.assertRaisesRegex(ValueError, "exactly one"):
                    self.validate()

    def test_duplicate_target_rejected(self):
        self.fake.db.get_value.return_value = "OTHER-MAPPING"
        with self.assertRaisesRegex(ValueError, "already exists"):
            self.validate()

    def test_existing_target_can_be_saved(self):
        self.fake.db.get_value.return_value = self.doc.name
        self.validate()

    def test_template_requires_installed_doctype(self):
        self.doc.mapping_type = "Item Group Template"
        self.doc.item = None
        self.doc.item_group_template = "IGT-1"
        self.fake.db.exists.return_value = False
        with self.assertRaisesRegex(ValueError, "not installed"):
            self.validate()

    def test_invalid_policy_rejected(self):
        self.doc.mapping_type = "Item Group Template"
        self.doc.item = None
        self.doc.item_group_template = "IGT-1"
        self.doc.template_item_validation = "Anything"
        with self.assertRaisesRegex(ValueError, "Invalid"):
            self.validate()

    def test_keys_separate_mapping_types(self):
        self.assertNotEqual(mapping.target_key("Item", "SAME"),
                            mapping.target_key("Item Group Template", "SAME"))


class MappingMigrationTests(TestCase):
    def test_backfill_preserves_names_settings_and_is_repeatable(self):
        row = Encounter(name="OLD-ITEM-NAME", item="ITEM-1", mapping_type=None,
                        item_group_template=None, is_active=0, encounter_status="DOC Confirm")
        updates = []
        def update(doctype, name, values, update_modified):
            self.assertFalse(update_modified)
            self.assertEqual(name, row.name)
            updates.append(values)
            for key, value in values.items():
                setattr(row, key, value)
        fake = SimpleNamespace(get_all=Mock(return_value=[row]), db=SimpleNamespace(set_value=update))
        with patch.object(add_mapping_targets, "frappe", fake):
            add_mapping_targets.execute()
            add_mapping_targets.execute()
        self.assertEqual(updates[0], updates[1])
        self.assertEqual(row.is_active, 0)
        self.assertEqual(row.encounter_status, "DOC Confirm")
        self.assertEqual(row.name, "OLD-ITEM-NAME")
        self.assertEqual(row.mapping_type, "Item")

    def test_schema_supports_nullable_unique_targets_and_optional_template_doctype(self):
        path = Path(controller.__file__).with_suffix(".json")
        schema = json.loads(path.read_text())
        fields = {field["fieldname"]: field for field in schema["fields"]}
        self.assertFalse(fields["item"]["reqd"])
        self.assertTrue(fields["item"]["unique"])
        self.assertTrue(fields["item_group_template"]["unique"])
        self.assertTrue(fields["target_key"]["unique"])
        self.assertEqual(fields["item_group_template"]["fieldtype"], "Dynamic Link")
        self.assertEqual(fields["item_group_template"]["options"], "mapping_type")
        self.assertEqual(schema["autoname"], "hash")
