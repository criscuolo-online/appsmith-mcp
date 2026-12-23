#!/usr/bin/env python
"""Probe the live Appsmith editor for responsive (Anvil) layout facts.

Usage (from the repo root, with the MCP server for that port disconnected: Firefox allows
only one BiDi session):

    .venv\\Scripts\\python.exe scripts/anvil_probe.py [ENV_FILE] [--build] [--out FILE]

ENV_FILE (or APPSMITH_ENV_FILE) is read like login.py does: only APPSMITH_BIDI_PORT and
APPSMITH_FIREFOX_PROFILE are used, to attach to the right Firefox. The probe works on the
editor page that Firefox has open; it never navigates.

Default mode is read-only. It reports:
  (a) the widget types registered in the editor's WidgetFactory, with their defaults;
  (b) the Business/Enterprise responsive widgets (Card, List View, Text List, Sheet, Toolbar
      Buttons) if registered;
  (c) the `layout` tree of the main canvas and of every Anvil container on the page;
  (d) whether the property-pane configs are reachable and serializable at runtime;
  (f) the package modules this app can consume and whether module widget types are registered.

`--build` also builds a probe page by dispatching the editor's own Anvil actions
(ANVIL_ADD_NEW_WIDGET, ANVIL_SECTION_ZONES_UPDATE) and answers (c) for 1 section / 2 zones /
1 widget, a modal and a card, (e) whether the editor's saga persists by itself (it watches the
layout PUT and re-reads the page from the server) and (f) whether a UI module widget can be
dropped on the page (only an inert module, without queries or JS objects, is ever dropped: a
real one could run its package queries on page load). It refuses to run unless the open app uses the Anvil layout and its name
starts with "zz-" (a throwaway app); it is not meant for real apps.
"""
import argparse
import asyncio
import json
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT / "src"))


def load_env(path_arg):
    raw = os.environ.get("APPSMITH_ENV_FILE") or path_arg
    if not raw:
        return
    from dotenv import dotenv_values

    path = Path(raw)
    if not path.is_absolute():
        path = ROOT / path
    for key, value in dotenv_values(path).items():
        if key in ("APPSMITH_BIDI_PORT", "APPSMITH_FIREFOX_PROFILE") and value and not os.environ.get(key):
            os.environ[key] = value


# Shared page-context helpers: the webpack module that exports WidgetFactory, found by
# searching module *source text* (no factory is executed except that one, which the editor
# has already loaded), and a JSON-safe copy of config objects (functions become markers).
HELPERS_JS = r"""
const __factory = (() => {
  let req = null;
  window.webpackChunkappsmith.push([[Symbol("anvil-probe")], {}, r => { req = r; }]);
  if (!req || !req.m) return null;
  for (const id of Object.keys(req.m)) {
    let src = "";
    try { src = String(req.m[id]); } catch (e) { continue; }
    if (!src.includes("widgetConfigMap") || !src.includes("getWidgetPropertyPaneContentConfig")) continue;
    const ex = req(id);
    for (const v of Object.values(ex || {})) {
      if (v && v.widgetConfigMap instanceof Map && typeof v.getWidgetPropertyPaneContentConfig === "function") return v;
    }
  }
  return null;
})();
const __safe = (v, depth = 0) => {
  if (typeof v === "function") return { __fn: true };
  if (v === null || typeof v !== "object") return v;
  if (depth > 8) return { __deep: true };
  if (Array.isArray(v)) return v.map(x => __safe(x, depth + 1));
  if (v instanceof RegExp) return { __regexp: String(v) };
  const o = {};
  for (const [k, x] of Object.entries(v)) {
    if (k === "$$typeof" || k === "_owner") continue;
    o[k] = __safe(x, depth + 1);
  }
  return o;
};
const __countFns = v => {
  if (typeof v === "function") return 1;
  if (!v || typeof v !== "object") return 0;
  return Object.values(v).reduce((n, x) => n + __countFns(x), 0);
};
const __layoutSystemOf = s => (((s.ui.applications || {}).currentApplication || {}).applicationDetail || {}).appPositioning?.type || "FIXED";
const __tree = cw => Object.values(cw)
  .filter(w => w.layout || ["SECTION_WIDGET", "ZONE_WIDGET"].includes(w.type) || w.detachFromLayout)
  .map(w => ({ widgetId: w.widgetId, widgetName: w.widgetName, type: w.type, parentId: w.parentId,
               children: w.children || [], detachFromLayout: !!w.detachFromLayout,
               zoneCount: w.zoneCount, spaceDistributed: w.spaceDistributed, flexGrow: w.flexGrow,
               layout: w.layout }));
const __moduleEntities = async id => {
  const pub = (await __api("GET", `/api/v1/modules/${id}`)).data || {};
  const r = await __api("GET", `/api/v1/modules/${pub.originModuleId || id}/entities`);
  const d = r.data || {};
  return { status: r.status, actions: (d.actions || []).length, jsCollections: (d.jsCollections || []).length };
};
const __api = async (method, url, body) => {
  const xsrf = decodeURIComponent((document.cookie.match(/XSRF-TOKEN=([^;]+)/) || [])[1] || "");
  const r = await fetch(url, { method, credentials: "include",
    headers: { "Accept": "application/json", "Content-Type": "application/json", "X-Requested-By": "Appsmith", "X-XSRF-TOKEN": xsrf },
    body: body ? JSON.stringify(body) : undefined });
  let j = null; try { j = await r.json(); } catch (e) {}
  return { ok: r.ok, status: r.status, data: j && j.data };
};
"""

READ_JS = r"""(async () => {
  %HELPERS%
  const s = window.__store.getState();
  const out = { path: location.pathname, layoutSystem: __layoutSystemOf(s),
                appId: s.ui.applications?.currentApplication?.id || null,
                pageId: s.entities.pageList?.currentPageId || null };
  out.factoryFound = !!__factory;
  if (__factory) {
    const types = Array.from(__factory.widgetConfigMap.keys());
    const family = t => t.startsWith("WDS_") ? "responsive" : ["SECTION_WIDGET", "ZONE_WIDGET"].includes(t) ? "anvil-layout"
      : t.startsWith("MODULE_WIDGET_") ? "module" : "classic";
    // (a) registry
    out.registry = types.filter(t => !t.startsWith("MODULE_WIDGET_")).map(t => {
      const c = __factory.widgetConfigMap.get(t) || {};
      return { type: t, family: family(t), name: c.name || c.displayName, hideCard: !!c.hideCard, isDeprecated: !!c.isDeprecated,
               tags: c.tags, searchTags: c.searchTags };
    });
    out.defaults = {};
    out.anvilConfig = {};
    for (const t of types) {
      const f = family(t);
      if (f !== "responsive" && f !== "anvil-layout") continue;
      const c = __factory.widgetConfigMap.get(t) || {};
      const d = {};
      for (const [k, v] of Object.entries(c)) {
        if (["name", "tags", "searchTags", "iconSVG", "thumbnailSVG", "hideCard", "isDeprecated", "features", "blueprint", "methods"].includes(k)) continue;
        if (typeof v !== "function") d[k] = __safe(v);
      }
      out.defaults[t] = d;
      try { out.anvilConfig[t] = __safe(__factory.getWidgetAnvilConfig(t)); } catch (e) { out.anvilConfig[t] = { error: String(e) }; }
    }
    // (b) Business/Enterprise responsive widgets (docs names), matched by display name or by the
    // type name the docs imply. The display name is `displayName` in the config map.
    const wanted = [["Card", "WDS_CARD_WIDGET"], ["List View", "WDS_LIST_VIEW_WIDGET"], ["Text List", "WDS_LIST_WIDGET"],
                    ["Sheet", "WDS_SHEET_WIDGET"], ["Toolbar Buttons", "WDS_TOOLBAR_BUTTONS_WIDGET"]];
    out.ee = wanted.map(([n, type]) => {
      const hits = out.registry.filter(r => r.family === "responsive"
        && ((r.name || "").toLowerCase() === n.toLowerCase() || r.type === type));
      return { wanted: n, found: hits.map(h => ({ type: h.type, name: h.name, hideCard: h.hideCard })) };
    });
    out.moduleWidgetTypes = types.filter(t => t.startsWith("MODULE_WIDGET_")).length;
    // (d) property-pane configs: reachable? serializable into widget_props.json shape?
    out.propertyPane = {};
    const flatten = (sections, configType) => {
      const props = {};
      const walk = (nodes, section) => {
        for (const n of nodes || []) {
          if (n.sectionName !== undefined && Array.isArray(n.children)) { walk(n.children, n.sectionName); continue; }
          if (n.propertyName) {
            props[n.propertyName] = { configType, controlType: n.controlType, label: n.label, section,
              isBindProperty: !!n.isBindProperty, isTriggerProperty: !!n.isTriggerProperty,
              isJSConvertible: !!n.isJSConvertible, helpText: typeof n.helpText === "string" ? n.helpText : undefined,
              validation: __safe(n.validation), hasHidden: typeof n.hidden === "function",
              hasDependencies: Array.isArray(n.dependencies) };
          }
          if (Array.isArray(n.children)) walk(n.children, section);
        }
      };
      walk(sections, null);
      return props;
    };
    for (const t of types) {
      if (family(t) !== "responsive" && family(t) !== "anvil-layout") continue;
      try {
        const content = __factory.getWidgetPropertyPaneContentConfig(t, {}) || [];
        const style = __factory.getWidgetPropertyPaneStyleConfig(t) || [];
        const props = { ...flatten(content, "content"), ...flatten(style, "style") };
        let meta = {};
        try { meta = __factory.getWidgetMetaPropertiesMap(t) || {}; } catch (e) {}
        out.propertyPane[t] = { contentSections: content.length, styleSections: style.length,
          properties: props, metaProperties: Object.keys(meta), functionsInRaw: __countFns(content) + __countFns(style) };
      } catch (e) {
        out.propertyPane[t] = { error: String(e) };
      }
    }
  }
  // (c) current page layout trees
  out.trees = __tree(s.entities.canvasWidgets || {});
  // (f) modules this app can consume
  if (out.appId) {
    const cons = await __api("GET", `/api/v1/packages/consumables?branchedApplicationId=${out.appId}`);
    out.consumables = { status: cons.status,
      modules: ((cons.data || {}).modules || []).map(m => ({ type: m.type, moduleUUID: m.moduleUUID, id: m.id })) };
    // UI modules: how many queries / JS objects each carries (the build only drops an inert one),
    // and whether the editor has an Anvil config for its widget type.
    for (const m of out.consumables.modules.filter(m => m.type === "UI_MODULE")) {
      m.entities = await __moduleEntities(m.id);
      try { m.anvilConfig = __factory ? __safe(__factory.getWidgetAnvilConfig(`MODULE_WIDGET_${m.moduleUUID}`)) : null; }
      catch (e) { m.anvilConfig = { error: String(e) }; }
    }
  }
  return JSON.stringify(out);
})()""".replace("%HELPERS%", HELPERS_JS)

BUILD_JS = r"""(async () => {
  %HELPERS%
  const store = window.__store;
  const st = () => store.getState();
  const app = st().ui.applications?.currentApplication || {};
  if (__layoutSystemOf(st()) !== "ANVIL" || !String(app.name || "").startsWith("zz-")) {
    return JSON.stringify({ refused: "build runs only in an Anvil app whose name starts with zz-" });
  }
  const pageId = st().entities.pageList.currentPageId;
  const sleep = ms => new Promise(r => setTimeout(r, ms));
  const waitFor = async (pred, ms) => { const end = Date.now() + ms; while (Date.now() < end) { const v = pred(); if (v) return v; await sleep(200); } return null; };
  const cw = () => st().entities.canvasWidgets || {};
  const newId = () => Math.random().toString(36).slice(2, 12);

  // Record layout saves (axios uses XHR; fetch too, to be sure). Restored in `finally`.
  const net = [];
  const XO = XMLHttpRequest.prototype.open, XS = XMLHttpRequest.prototype.send, F = window.fetch;
  XMLHttpRequest.prototype.open = function (m, u) { this.__probe = { method: m, url: String(u) }; return XO.apply(this, arguments); };
  XMLHttpRequest.prototype.send = function () {
    const rec = this.__probe;
    if (rec && /\/api\/v1\/layouts\//.test(rec.url)) {
      rec.at = Date.now(); net.push(rec);
      this.addEventListener("loadend", () => { rec.status = this.status; });
    }
    return XS.apply(this, arguments);
  };
  window.fetch = function (u, o) {
    const url = String(u && u.url || u);
    if (/\/api\/v1\/layouts\//.test(url)) {
      const rec = { method: (o && o.method) || "GET", url, at: Date.now(), via: "fetch" }; net.push(rec);
      return F.apply(this, arguments).then(r => { rec.status = r.status; return r; });
    }
    return F.apply(this, arguments);
  };
  const savesSince = async (t0, ms = 6000) => {
    await waitFor(() => net.some(n => n.at >= t0 && n.method === "PUT" && n.status), ms);
    await sleep(500);
    return net.filter(n => n.at >= t0).map(n => ({ method: n.method, status: n.status ?? null,
      path: n.url.replace(/\?.*$/, "").replace(/[0-9a-f]{24}/g, "<id>") }));
  };
  const mainHighlight = (canvasId = "0") => {
    const c = cw()[canvasId];
    const top = c.layout[0];
    return { canvasId, layoutId: top.layoutId, layoutOrder: [top.layoutId], rowIndex: top.layout.length,
             posX: 0, posY: 0, alignment: "start", dropZone: {}, height: 0, width: 0, isVertical: false,
             edgeDetails: { top: false, bottom: false, left: false, right: false } };
  };
  const addWidget = async (type, highlight, draggedOn, detach = false) => {
    const id = newId();
    const t0 = Date.now();
    store.dispatch({ type: "ANVIL_ADD_NEW_WIDGET", payload: {
      newWidget: { newWidgetId: id, type, width: 0, height: 0, detachFromLayout: detach },
      highlight, dragMeta: { draggedOn, draggedWidgetTypes: "WIDGETS" } } });
    const w = await waitFor(() => cw()[id], 8000);
    const saves = await savesSince(t0);
    return { type, draggedOn, widgetId: id, added: !!w, parentId: w ? w.parentId : null, saves };
  };
  const serverDsl = async () => {
    const r = await __api("GET", `/api/v1/pages/${pageId}`);
    return (((r.data || {}).layouts || [])[0] || {}).dsl || null;
  };
  const dslIds = dsl => { const ids = []; const walk = n => { if (!n) return; ids.push(n.widgetId); (n.children || []).forEach(walk); }; walk(dsl); return ids; };

  const steps = [], snapshots = {};
  try {
    // 1. A button dropped on the main canvas: the saga creates the Section and Zone itself.
    const s1 = await addWidget("WDS_BUTTON_WIDGET", mainHighlight(), "MAIN_CANVAS");
    steps.push({ step: "button on main canvas", ...s1 });
    snapshots.oneSectionOneZone = __tree(cw());
    const section = Object.values(cw()).find(w => w.type === "SECTION_WIDGET");
    // 2. Two zones in that section.
    if (section) {
      const t0 = Date.now();
      store.dispatch({ type: "ANVIL_SECTION_ZONES_UPDATE", payload: { sectionWidgetId: section.widgetId, zoneCount: 2 } });
      const two = await waitFor(() => (cw()[section.widgetId].children || []).length === 2, 8000);
      steps.push({ step: "section zones -> 2", ok: !!two, saves: await savesSince(t0) });
      snapshots.oneSectionTwoZonesOneWidget = __tree(cw());
      // 3. A paragraph inside the (empty) second zone.
      const zone2 = cw()[(cw()[section.widgetId].children || [])[1]];
      if (zone2 && zone2.layout) {
        const top = zone2.layout[0];
        const h = { ...mainHighlight(zone2.widgetId), layoutId: top.layoutId, layoutOrder: [top.layoutId], rowIndex: top.layout.length };
        steps.push({ step: "paragraph in zone 2", highlight: h, ...(await addWidget("WDS_PARAGRAPH_WIDGET", h, "ZONE")) });
      }
      // 4. A heading dropped on the section itself: expected to create a third zone.
      const sec = cw()[section.widgetId];
      if (sec.layout) {
        const top = sec.layout[0];
        const h = { ...mainHighlight(sec.widgetId), layoutId: top.layoutId, layoutOrder: [top.layoutId], rowIndex: top.layout.length };
        const r = await addWidget("WDS_HEADING_WIDGET", h, "SECTION");
        steps.push({ step: "heading on section", highlight: h, zonesAfter: (cw()[section.widgetId].children || []).length, ...r });
      }
    }
    // 5. A modal (detached) and a paragraph inside it.
    const m = await addWidget("WDS_MODAL_WIDGET", mainHighlight(), "MAIN_CANVAS", true);
    steps.push({ step: "modal", ...m });
    if (m.added && cw()[m.widgetId].layout) {
      const r = await addWidget("WDS_PARAGRAPH_WIDGET", mainHighlight(m.widgetId), "MAIN_CANVAS");
      steps.push({ step: "paragraph in modal", ...r });
    }
    snapshots.modal = __tree(cw()).filter(w => w.widgetId === m.widgetId || w.parentId === m.widgetId
      || (cw()[w.parentId] && cw()[w.parentId].parentId === m.widgetId));
    // 6. A card on the main canvas, and a paragraph dropped on the card's own layout. Kept as
    // run: the card's layout is a WIDGET_COLUMN with isDropTarget false, so the paragraph is
    // saved but never rendered. The real drop target is the ZONE_WIDGET the card creates inside
    // itself (see docs/anvil-probe-findings.md).
    if (__factory && __factory.widgetConfigMap.has("WDS_CARD_WIDGET")) {
      const c = await addWidget("WDS_CARD_WIDGET", mainHighlight(), "MAIN_CANVAS");
      steps.push({ step: "card", ...c });
      const card = cw()[c.widgetId];
      if (card && card.layout) {
        const top = card.layout[0];
        const h = { ...mainHighlight(card.widgetId), layoutId: top.layoutId, layoutOrder: [top.layoutId], rowIndex: top.layout.length };
        steps.push({ step: "paragraph in card", highlight: h, ...(await addWidget("WDS_PARAGRAPH_WIDGET", h, "ZONE")) });
      }
      snapshots.card = __tree(cw()).filter(w => w.widgetId === c.widgetId || w.parentId === c.widgetId);
    }
    // 7. (f) A UI module widget dropped like any widget, if the app can consume one.
    const appId = app.id;
    const cons = await __api("GET", `/api/v1/packages/consumables?branchedApplicationId=${appId}`);
    // Only an inert UI module (no queries, no JS objects) is dropped: a real one could run its
    // package queries on page load.
    let ui = null;
    for (const mm of ((cons.data || {}).modules || []).filter(mm => mm.type === "UI_MODULE")) {
      const e = await __moduleEntities(mm.id);
      if (e.status === 200 && e.actions === 0 && e.jsCollections === 0) { ui = mm; break; }
    }
    if (ui) {
      const r = await addWidget(`MODULE_WIDGET_${ui.moduleUUID}`, mainHighlight(), "MAIN_CANVAS");
      let instances = null;
      const end = Date.now() + 15000;
      while (Date.now() < end) {
        const li = await __api("GET", `/api/v1/moduleInstances?contextId=${pageId}&contextType=PAGE&viewMode=false`);
        instances = ((li.data || {}).moduleInstances || []).map(i => ({ type: i.type, widgetId: i.widgetId || null }));
        if (instances.length) break;
        await sleep(1000);
      }
      steps.push({ step: "UI module widget", ...r, moduleInstances: instances });
    } else {
      steps.push({ step: "UI module widget", skipped: "no inert UI module (without queries / JS objects) consumable by this app", consumableTypes: ((cons.data || {}).modules || []).map(mm => mm.type) });
    }
  } catch (e) {
    steps.push({ error: String(e && e.stack || e) });
  } finally {
    XMLHttpRequest.prototype.open = XO; XMLHttpRequest.prototype.send = XS; window.fetch = F;
  }
  // (e) Did the saga's own save land? Compare the live tree with the page as the server has it.
  await sleep(3000);
  const dsl = await serverDsl();
  const live = Object.keys(cw());
  const saved = new Set(dslIds(dsl));
  const missing = live.filter(id => !saved.has(id));
  const layoutOf = id => { const f = n => !n ? null : n.widgetId === id ? n : (n.children || []).map(f).find(Boolean) || null; const n = f(dsl); return n ? n.layout : undefined; };
  const layoutsMatch = Object.values(cw()).filter(w => w.layout).every(w => JSON.stringify(layoutOf(w.widgetId)) === JSON.stringify(w.layout));
  return JSON.stringify({ steps, snapshots, persistence: { liveWidgets: live.length, savedWidgets: saved.size,
    missingOnServer: missing, layoutsMatchServer: layoutsMatch }, finalTrees: __tree(cw()) });
})()""".replace("%HELPERS%", HELPERS_JS)


def summarize(read):
    reg = read.get("registry") or []
    fam = {}
    for r in reg:
        fam.setdefault(r["family"], []).append(r["type"])
    pp = read.get("propertyPane") or {}
    return {
        "layoutSystem": read.get("layoutSystem"),
        "factoryFound": read.get("factoryFound"),
        "(a) registered": {k: len(v) for k, v in fam.items()},
        "(a) responsive types": sorted(fam.get("responsive", []) + fam.get("anvil-layout", [])),
        "(b) ee": read.get("ee"),
        "(d) property pane": {t: (v.get("error") or f"{len(v['properties'])} props, "
                                   f"{v['contentSections']}+{v['styleSections']} sections")
                              for t, v in sorted(pp.items())},
        "(f) consumables": read.get("consumables"),
        "(f) module widget types registered": read.get("moduleWidgetTypes"),
    }


async def evaluate(client, expression, timeout=300):
    """Like BiDiClient.run_snippet, but with a longer wait: the build waits for saves."""
    result = await client._send("script.evaluate", {
        "expression": expression, "target": {"context": client.context_id},
        "awaitPromise": True, "resultOwnership": "none"}, timeout=timeout)
    if result.get("type") == "exception":
        raise RuntimeError(f"JS exception: {result.get('exceptionDetails')}")
    return client._unwrap_remote_value(result.get("result"))


async def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("env_file", nargs="?")
    ap.add_argument("--build", action="store_true", help="build the probe page (throwaway zz- Anvil app only)")
    ap.add_argument("--out", help="write the full JSON result to this file")
    args = ap.parse_args()
    load_env(args.env_file)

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
        result = {"read": json.loads(await client.run_snippet(READ_JS))}
        if args.build:
            result["build"] = json.loads(await evaluate(client, BUILD_JS))
            result["readAfterBuild"] = {"trees": json.loads(await client.run_snippet(READ_JS)).get("trees")}
    finally:
        await client.close()

    if args.out:
        Path(args.out).write_text(json.dumps(result, indent=1, ensure_ascii=False), encoding="utf-8")
    report = {"summary": summarize(result["read"])}
    if "build" in result:
        b = result["build"]
        report["build"] = {"refused": b.get("refused"), "steps": b.get("steps"), "persistence": b.get("persistence")}
    print(json.dumps(report, indent=1, ensure_ascii=False))


if __name__ == "__main__":
    asyncio.run(main())
