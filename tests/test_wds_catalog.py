"""The widget catalog covers the responsive (Anvil / WDS) family and merges a local overlay."""

import asyncio
import json
import sys
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from appsmith_mcp import server  # noqa: E402

PKG = Path(server.__file__).parent

# Public (Community Edition) responsive types: Section, Zone and every WDS widget that has a
# folder under app/client/src/widgets/wds/ on the upstream `release` branch.
CE_TYPES = {
    "SECTION_WIDGET", "ZONE_WIDGET",
    "WDS_BUTTON_WIDGET", "WDS_CHECKBOX_GROUP_WIDGET", "WDS_CHECKBOX_WIDGET",
    "WDS_COMBOBOX_WIDGET", "WDS_CURRENCY_INPUT_WIDGET", "WDS_CUSTOM_WIDGET",
    "WDS_DATEPICKER_WIDGET", "WDS_EMAIL_INPUT_WIDGET", "WDS_HEADING_WIDGET",
    "WDS_ICON_BUTTON_WIDGET", "WDS_INLINE_BUTTONS_WIDGET", "WDS_INPUT_WIDGET",
    "WDS_KEY_VALUE_WIDGET", "WDS_MENU_BUTTON_WIDGET", "WDS_MODAL_WIDGET",
    "WDS_MULTI_SELECT_WIDGET", "WDS_MULTILINE_INPUT_WIDGET", "WDS_NUMBER_INPUT_WIDGET",
    "WDS_PARAGRAPH_WIDGET", "WDS_PASSWORD_INPUT_WIDGET", "WDS_PHONE_INPUT_WIDGET",
    "WDS_RADIO_GROUP_WIDGET", "WDS_SELECT_WIDGET", "WDS_STATS_WIDGET",
    "WDS_SWITCH_GROUP_WIDGET", "WDS_SWITCH_WIDGET", "WDS_TABLE_WIDGET",
    "WDS_TOOLBAR_BUTTONS_WIDGET",
}
RESPONSIVE_PREFIXES = ("WDS_",)


def _is_responsive_key(key):
    return key.startswith(RESPONSIVE_PREFIXES) or key in ("SECTION_WIDGET", "ZONE_WIDGET")


CUSTOM_STYLING = ("customAccentColor", "customBackgroundColor", "customBorderColor", "customBorderRadius",
                  "customBorderWidth", "customTextColor", "customCSS")


def _versioned_only():
    """The catalog as the versioned file alone gives it, whatever local overlay a developer has."""
    with tempfile.TemporaryDirectory() as d:
        shutil.copy(PKG / "widget_props.json", Path(d) / "widget_props.json")
        return server.load_widget_props(Path(d))


class WdsCatalogTests(unittest.TestCase):
    def setUp(self):
        patcher = patch.object(server, "WIDGET_PROPS", _versioned_only())
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_catalog_has_core_wds_types(self):
        for t in ("SECTION_WIDGET", "ZONE_WIDGET", "WDS_TABLE_WIDGET", "WDS_BUTTON_WIDGET",
                  "WDS_PARAGRAPH_WIDGET", "WDS_CUSTOM_WIDGET", "WDS_MODAL_WIDGET"):
            self.assertIn(t, server.WIDGET_PROPS, t)
            self.assertEqual(server.WIDGET_PROPS[t].get("family"), "responsive", t)
            self.assertTrue(server.WIDGET_PROPS[t].get("properties"), t)

    def test_local_catalog_merges(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "widget_props.json").write_text(json.dumps({"A_WIDGET": {"defaults": {}}}))
            (Path(d) / "widget_props.local.json").write_text(json.dumps(
                {"WDS_FAKE_WIDGET": {"family": "responsive", "defaults": {}, "properties": {}}}))
            merged = server.load_widget_props(Path(d))
        self.assertEqual(set(merged), {"A_WIDGET", "WDS_FAKE_WIDGET"})

    def test_missing_local_catalog_is_fine(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "widget_props.json").write_text(json.dumps({"A_WIDGET": {}}))
            self.assertEqual(set(server.load_widget_props(Path(d))), {"A_WIDGET"})

    def test_corrupt_local_catalog_is_skipped(self):
        for bad in ('{"WDS_FAKE_WIDGET": {"defaults": ', "[]", "not json at all", ""):
            with self.subTest(bad=bad), tempfile.TemporaryDirectory() as d:
                (Path(d) / "widget_props.json").write_text(json.dumps({"A_WIDGET": {}}))
                (Path(d) / "widget_props.local.json").write_text(bad)
                self.assertEqual(set(server.load_widget_props(Path(d))), {"A_WIDGET"})

    def test_local_overlay_adds_property_to_existing_type(self):
        base = {"WDS_X_WIDGET": {"family": "responsive", "defaults": {"a": 1}, "metaProperties": ["m"],
                                 "properties": {"text": {"label": "Text"}, "other": {"label": "Other"}}}}
        overlay = {"WDS_X_WIDGET": {"defaults": {"b": 2}, "metaProperties": ["n"],
                                    "properties": {"customCSS": {"label": "CSS"}}}}
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "widget_props.json").write_text(json.dumps(base))
            (Path(d) / "widget_props.local.json").write_text(json.dumps(overlay))
            entry = server.load_widget_props(Path(d))["WDS_X_WIDGET"]
        self.assertEqual(set(entry["properties"]), {"text", "other", "customCSS"})
        self.assertEqual(entry["defaults"], {"a": 1, "b": 2})
        self.assertEqual(entry["metaProperties"], ["m", "n"])
        self.assertEqual(entry["family"], "responsive")

    def test_versioned_catalog_has_no_custom_styling_properties(self):
        versioned = json.loads((PKG / "widget_props.json").read_text(encoding="utf-8"))
        for t in CE_TYPES:
            leaked = set(CUSTOM_STYLING) & (set(versioned[t].get("properties", {})) | set(versioned[t].get("defaults", {})))
            self.assertEqual(leaked, set(), t)

    def test_list_widget_types_family_filter(self):
        responsive = asyncio.run(server.list_widget_types(family="responsive"))
        classic = asyncio.run(server.list_widget_types(family="classic"))
        everything = asyncio.run(server.list_widget_types())
        self.assertIn("WDS_BUTTON_WIDGET", responsive)
        self.assertNotIn("BUTTON_WIDGET", responsive)
        self.assertIn("BUTTON_WIDGET", classic)
        self.assertNotIn("WDS_BUTTON_WIDGET", classic)
        self.assertEqual(sorted(set(responsive) | set(classic)), everything)

    def test_no_ee_types_in_versioned_catalog(self):
        versioned = json.loads((PKG / "widget_props.json").read_text(encoding="utf-8"))
        responsive = {k for k in versioned if _is_responsive_key(k)}
        self.assertEqual(responsive - CE_TYPES, set(), "EE types belong in widget_props.local.json")
        self.assertEqual(CE_TYPES - responsive, set(), "missing CE types")
        for k in responsive:
            self.assertEqual(versioned[k].get("family"), "responsive", k)
        for k in set(versioned) - responsive:
            self.assertNotEqual(versioned[k].get("family"), "responsive", k)


if __name__ == "__main__":
    unittest.main()
