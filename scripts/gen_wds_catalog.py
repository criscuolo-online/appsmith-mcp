#!/usr/bin/env python
"""Generate the responsive (Anvil / WDS) widget catalog from the live editor.

Usage (from the repo root, with the MCP server for that port disconnected: Firefox allows
only one BiDi session, and with an Anvil app's editor open in that Firefox):

    .venv\\Scripts\\python.exe scripts/gen_wds_catalog.py [ENV_FILE] [--dry-run]

The editor's `WidgetFactory` holds every registered widget's defaults, meta properties and
property-pane config (see docs/anvil-probe-findings.md, (d)). This script reads them for each
`WDS_*` type plus Section and Zone, in the `widget_props.json` entry shape, and splits them:

  * public (Community Edition) types go into `src/appsmith_mcp/widget_props.json`:
    Section, Zone and every WDS widget that has a folder under
    `app/client/src/widgets/wds/` upstream (the list is CE_TYPES below);
  * everything else (types only a paid edition registers) goes into the git-ignored
    `src/appsmith_mcp/widget_props.local.json`, which the server merges over the versioned file;
  * a CE type's own entry keeps only the properties the public source declares (a
    `propertyName: "..."` literal in that widget's folder, or in a WDS folder it imports). The
    editor's live config adds more to some CE types (e.g. a "Custom styling" section); those
    extra properties go to the local file as a per-property extension of the CE type.

Needs the `gh` CLI (public repo, read only) to read the upstream source.

Only responsive keys are rewritten: the classic entries of `widget_props.json` are left as they
are, byte for byte. Conditional visibility (`hidden` functions) cannot be serialized and is lost.
"""
import argparse
import asyncio
import json
import re
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))

from anvil_probe import HELPERS_JS, load_env  # noqa: E402

PKG = ROOT / "src" / "appsmith_mcp"
VERSIONED = PKG / "widget_props.json"
LOCAL = PKG / "widget_props.local.json"

# Public responsive types: Section, Zone and the WDS widgets that have a folder under
# app/client/src/widgets/wds/ on appsmithorg/appsmith `release`. Keep in step with
# tests/test_wds_catalog.py.
CE_TYPES = frozenset({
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
})

UPSTREAM = "repos/appsmithorg/appsmith"
UPSTREAM_REF = "release"
WDS_DIR = "app/client/src/widgets/wds/"
# Types whose folder builds property names at run time (`propertyName: event`): the public
# source cannot list them all, so their live properties are kept unfiltered.
SOURCE_PATH = re.compile(r"^" + re.escape(WDS_DIR) + r"(WDS[A-Za-z]+)/(?!component/)(?!.*(?:test|stories|\.snap)).*\.tsx?$")


DYNAMIC_NAME = re.compile(r"propertyName:\s*([A-Za-z_]\w*)\s*[,}]")


def gh_api(path, raw=False):
    cmd = ["gh", "api"] + (["-H", "Accept: application/vnd.github.raw"] if raw else []) + [path]
    out = subprocess.run(cmd, capture_output=True, check=True)
    return out.stdout.decode("utf-8", "replace")


def fetch_public_sources():
    """{folder: [source text, ...]} for the non-component source files of every WDS folder."""
    tree = json.loads(gh_api(f"{UPSTREAM}/git/trees/{UPSTREAM_REF}?recursive=1"))["tree"]
    paths = [t["path"] for t in tree if t["type"] == "blob" and SOURCE_PATH.match(t["path"])]
    with ThreadPoolExecutor(8) as ex:
        texts = list(ex.map(lambda p: gh_api(f"{UPSTREAM}/contents/{p}?ref={UPSTREAM_REF}", raw=True), paths))
    folders = {}
    for p, text in zip(paths, texts):
        folders.setdefault(SOURCE_PATH.match(p).group(1), []).append(text)
    return folders


def public_property_names(folders):
    """{type: set of public property names, or None when they are built at run time}.

    A type's folder is read together with every WDS folder it imports (inputs spread the
    base input config), transitively."""
    type_of, imports, names, dynamic = {}, {}, {}, set()
    for folder, texts in folders.items():
        body = "\n".join(texts)
        m = re.search(r'static type = "([A-Z_]+)"', body)
        if m:
            type_of[folder] = m.group(1)
        elif folder == "WDSSectionWidget":
            type_of[folder] = "SECTION_WIDGET"
        elif folder == "WDSZoneWidget":
            type_of[folder] = "ZONE_WIDGET"
        imports[folder] = set(re.findall(r'from "[^"]*?/(WDS[A-Za-z]+)[/"]', body)) - {folder}
        names[folder] = set(re.findall(r"""propertyName:\s*["'`]([^"'`]+)["'`]""", body))
        if any(m not in ("string", "keyof") for m in DYNAMIC_NAME.findall(body)):
            dynamic.add(folder)
    result = {}
    for folder, t in type_of.items():
        seen, todo = set(), [folder]
        while todo:
            f = todo.pop()
            if f in seen or f not in folders:
                continue
            seen.add(f)
            todo.extend(imports[f])
        result[t] = None if seen & dynamic else set().union(*(names[f] for f in seen))
    return result


# Config entries that are not widget properties, and per-session noise.
NOT_DEFAULTS = {"name", "displayName", "tags", "searchTags", "iconSVG", "thumbnailSVG", "hideCard",
                "isDeprecated", "features", "blueprint", "methods", "key", "onCanvasUI"}

DUMP_JS = r"""(async () => {
  %HELPERS%
  if (!__factory) return JSON.stringify({ error: "WidgetFactory not found: open an Anvil app editor" });
  const wanted = t => t.startsWith("WDS_") || t === "SECTION_WIDGET" || t === "ZONE_WIDGET";
  const flatten = (sections, configType) => {
    const props = {};
    const walk = (nodes, section) => {
      for (const n of nodes || []) {
        if (n.sectionName !== undefined && Array.isArray(n.children)) { walk(n.children, n.sectionName); continue; }
        if (n.propertyName) {
          props[n.propertyName] = { configType, controlType: n.controlType, label: n.label, section,
            isBindProperty: !!n.isBindProperty, isTriggerProperty: !!n.isTriggerProperty,
            isJSConvertible: !!n.isJSConvertible,
            helpText: typeof n.helpText === "string" ? n.helpText : undefined,
            placeholderText: typeof n.placeholderText === "string" ? n.placeholderText : undefined,
            defaultValue: typeof n.defaultValue === "function" ? undefined : __safe(n.defaultValue),
            options: Array.isArray(n.options) ? __safe(n.options) : undefined,
            validation: __safe(n.validation) };
        }
        if (Array.isArray(n.children)) walk(n.children, section);
      }
    };
    walk(sections, null);
    return props;
  };
  const out = {};
  for (const t of Array.from(__factory.widgetConfigMap.keys()).filter(wanted)) {
    const c = __factory.widgetConfigMap.get(t) || {};
    const defaults = {};
    for (const [k, v] of Object.entries(c)) if (typeof v !== "function") defaults[k] = __safe(v);
    try {
      const content = __factory.getWidgetPropertyPaneContentConfig(t, {}) || [];
      const style = __factory.getWidgetPropertyPaneStyleConfig(t) || [];
      let meta = {};
      try { meta = __factory.getWidgetMetaPropertiesMap(t) || {}; } catch (e) {}
      out[t] = { displayName: c.displayName || c.name || null, defaults,
                 metaProperties: Object.keys(meta),
                 properties: { ...flatten(content, "content"), ...flatten(style, "style") } };
    } catch (e) {
      out[t] = { error: String(e) };
    }
  }
  return JSON.stringify(out);
})()""".replace("%HELPERS%", HELPERS_JS)


# A list longer than this (the icon name list, currency and dial codes) is replaced by its count.
MAX_LIST_ITEMS = 100


def slim(value):
    """Drop what bloats the catalog without informing a caller: minified validator source
    (`fnString`) and very long lists, which become a `<key>Count` next to the key."""
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            if k == "fnString":
                continue
            if isinstance(v, list) and len(v) > MAX_LIST_ITEMS:
                out[k + "Count"] = len(v)
                continue
            out[k] = slim(v)
        return out
    if isinstance(value, list):
        return [slim(v) for v in value]
    return value


def build_entry(raw):
    """One catalog entry in the `widget_props.json` shape, from the browser's dump."""
    defaults = {k: v for k, v in raw["defaults"].items() if k not in NOT_DEFAULTS}
    properties = {}
    for name, p in raw["properties"].items():
        # Mirror the classic entries: a key with no value, or a false isJSConvertible, is omitted.
        cleaned = {k: v for k, v in p.items() if v is not None and not (k == "isJSConvertible" and v is False)}
        properties[name] = slim(cleaned)
    entry = {"family": "responsive", "defaults": defaults,
             "metaProperties": raw["metaProperties"], "properties": properties}
    if raw.get("displayName"):
        entry["displayName"] = raw["displayName"]
    return entry


def is_responsive_key(key):
    return key.startswith("WDS_") or key in ("SECTION_WIDGET", "ZONE_WIDGET")


def split_catalog(dump, public=None):
    """(ce, local): dicts of responsive entries, split by CE_TYPES membership.

    `public` is {type: allowed property names or None}. A CE entry keeps only those properties;
    the rest, and any default of the same name, become a per-property extension entry in `local`
    (merged over the CE entry by the server). Without `public` nothing is filtered."""
    ce, local = {}, {}
    for t, raw in sorted(dump.items()):
        entry = build_entry(raw)
        if t not in CE_TYPES:
            local[t] = entry
            continue
        allowed = (public or {}).get(t)
        if allowed is not None:
            extra = {n: p for n, p in entry["properties"].items() if n not in allowed}
            if extra:
                entry["properties"] = {n: p for n, p in entry["properties"].items() if n in allowed}
                extra_defaults = {n: entry["defaults"].pop(n) for n in list(entry["defaults"]) if n in extra}
                local[t] = {"properties": extra, **({"defaults": extra_defaults} if extra_defaults else {})}
        ce[t] = entry
    return ce, local


def format_json(data):
    """The byte format of widget_props.json: indent 2, sorted keys, CRLF, no trailing newline."""
    return json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False).replace("\n", "\r\n")


def write_catalogs(ce, local):
    versioned = json.loads(VERSIONED.read_text(encoding="utf-8"))
    merged = {k: v for k, v in versioned.items() if not is_responsive_key(k)}
    merged.update(ce)
    VERSIONED.write_bytes(format_json(merged).encode("utf-8"))
    if local:
        LOCAL.write_bytes(format_json(local).encode("utf-8"))
    elif LOCAL.exists():
        LOCAL.unlink()


async def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("env_file", nargs="?")
    ap.add_argument("--dry-run", action="store_true", help="print the split, write nothing")
    args = ap.parse_args()
    load_env(args.env_file)
    sys.path.insert(0, str(ROOT / "src"))
    from appsmith_mcp.bidi import BiDiClient
    from appsmith_mcp.snippets import BOOTSTRAP_JS

    client = BiDiClient()
    await client.connect()
    try:
        for _ in range(30):
            if await client.run_snippet(BOOTSTRAP_JS):
                break
            await asyncio.sleep(1)
        else:
            raise SystemExit("Redux store not found: open an Appsmith editor page first.")
        dump = json.loads(await client.run_snippet(DUMP_JS))
    finally:
        await client.close()
    if "error" in dump:
        raise SystemExit(dump["error"])
    failed = {t: v["error"] for t, v in dump.items() if "error" in v}
    if failed:
        raise SystemExit(f"property-pane config failed for: {failed}")
    public = public_property_names(fetch_public_sources())
    ce, local = split_catalog(dump, public)
    print(json.dumps({"ce": len(ce), "local": len(local), "ceTypes": sorted(ce),
                      "localTypes": sorted(t for t in local if t not in CE_TYPES),
                      "ceExtensions": {t: sorted(local[t]["properties"]) for t in sorted(local) if t in CE_TYPES},
                      "ceProperties": {t: len(e["properties"]) for t, e in sorted(ce.items())},
                      "unfilteredCe": sorted(t for t in CE_TYPES if public.get(t, 0) is None),
                      "noPublicSource": sorted(t for t in CE_TYPES if t not in public),
                      "missingCe": sorted(CE_TYPES - set(ce))}, indent=1))
    if not args.dry_run:
        write_catalogs(ce, local)


if __name__ == "__main__":
    asyncio.run(main())
