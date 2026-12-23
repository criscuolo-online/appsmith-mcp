"""Run the real MCP snippets in Node against a fake Appsmith Redux store.

`FakeClient` stands in for `BiDiClient`: it composes the script with the same
`build_snippet_script` the real client uses, then evaluates it in Node with a minimal
`window.__store` (canvasWidgets / actions / page context), a recording `fetch`, and the
dispatch handlers the snippets rely on. Each call's evidence (dispatched actions, HTTP
requests, final widgets) is kept on the client for assertions.
"""

import json
import subprocess
import tempfile
from pathlib import Path

from appsmith_mcp.bidi import build_snippet_script

FAKE_ENV_JS = r"""
const __log = { dispatched: [], fetches: [] };
const __state = {
  entities: {
    canvasWidgets: __SEED.widgets,
    actions: __SEED.actions || [],
    jsActions: __SEED.jsActions || [],
    // Appsmith reloads the page list with the app it opens: by default it follows the current
    // application. A seed can pin it (e.g. a stale list of another app).
    pageList: __SEED.pageList || { currentPageId: "p1",
      get applicationId() { const a = __state.ui.applications.currentApplication; return (a && a.id) || ""; },
      get pages() {
        const a = __state.ui.applications.currentApplication;
        return a && Array.isArray(a.pages) && a.pages.length
          ? a.pages.map((p, i) => ({ pageId: p.id, basePageId: p.baseId || p.id, pageName: `Page${i + 1}` }))
          : [{ pageId: "p1", pageName: "Page1" }];
      } },
    app: { store: {} },
    workflows: __SEED.workflows || {},
    moduleInstances: __SEED.moduleInstances || {},
    modules: __SEED.moduleEntities || {},
    moduleInstanceEntities: __SEED.moduleInstanceEntities || { actions: [], jsCollections: [] },
    datasources: { list: __SEED.datasources || [] },
    plugins: { list: __SEED.plugins || [] },
  },
  ui: {
    pageWidgets: { p1: { layoutId: "l1" } },
    applications: { currentApplication: { id: "a1", name: "App" } },
    editor: { currentPageId: "p1", loadingStates: {} },
    appTheming: { selectedTheme: { properties: { colors: { primaryColor: "#553DE9" } } } },
    ...(__SEED.ui || {}),
  },
  evaluations: { tree: {} },
};
let __n = 1;
const __subs = new Set();
const __notify = () => { for (const fn of __subs) fn(); };
// The server's copy of what the editor saves asynchronously: JS bodies, query configs, the DSL.
const __server = { js: JSON.parse(JSON.stringify((__SEED.jsActions || []).map(j => j.config))), actions: {}, dsl: null };
const __pending = {};   // saga name -> timer, for the debounce / takeLatest / takeLeading ones
const __setPath = (obj, path, value) => {
  const keys = String(path).replace(/\[(\d+)\]/g, ".$1").split(".");
  let o = obj;
  for (const k of keys.slice(0, -1)) { if (o[k] == null || typeof o[k] !== "object") o[k] = {}; o = o[k]; }
  o[keys[keys.length - 1]] = value;
};
const __flatten = dsl => {
  const out = {};
  (function walk(n) { out[n.widgetId] = { ...n, children: (n.children || []).map(c => c.widgetId) }; (n.children || []).forEach(walk); })(JSON.parse(JSON.stringify(dsl)));
  return out;
};
// Like immer: with `__SEED.frozen` the store's widgets cannot be changed in place.
const __freeze = o => { if (o && typeof o === "object" && !Object.isFrozen(o)) { Object.freeze(o); Object.values(o).forEach(__freeze); } return o; };
if (__SEED.frozen) __freeze(__state.entities.canvasWidgets);
// The editor URL of an app, as the address bar shows it once the editor holds that app: the
// slug form when the app has a slug, else the legacy id form. No app: the dashboard.
// The page is the app's default page (its first, when the app lists pages), else "p1".
const __pageOf = app => (Array.isArray(app.pages) && app.pages.length
  && ((app.pages.find(p => p.isDefault) || app.pages[0]).id)) || "p1";
const __urlFor = app => !app || !app.id ? "http://appsmith/applications"
  : app.slug ? `http://appsmith/app/${app.slug}/page1-${__pageOf(app)}/edit`
  : `http://appsmith/applications/${app.id}/pages/${__pageOf(app)}/edit`;
const __defaultUrl = __urlFor(__state.ui.applications && __state.ui.applications.currentApplication);
if (__SEED.appLoadsAfterMs) {
  // The editor is still (re)initialising: no current application (or a stale one,
  // `__SEED.staleApp`) until it has loaded.
  const loaded = __state.ui.applications.currentApplication;
  __state.ui.applications = { ...__state.ui.applications, currentApplication: __SEED.staleApp || {} };
  setTimeout(() => { __state.ui.applications = { ...__state.ui.applications, currentApplication: loaded }; }, __SEED.appLoadsAfterMs);
}
globalThis.window = globalThis;
globalThis.document = { cookie: "XSRF-TOKEN=x", querySelector: () => null, location: { href: __SEED.url || __defaultUrl },
                        visibilityState: __SEED.visibility || "visible" };
window.location = document.location;
if (__SEED.dom) {
  // Optional fake DOM: `__SEED.dom` lists elements as {match: [selector, ...], width, height,
  // text}. A selector list ("a, b") matches an element when any part is in its `match`.
  const elementOf = e => ({
    getBoundingClientRect: () => ({ x: e.x || 0, y: e.y || 0, width: e.width || 0, height: e.height || 0 }),
    scrollIntoView: () => {},
    __opacity: e.opacity === undefined ? 1 : e.opacity,
    innerText: e.text || "",
    querySelectorAll: () => [],
  });
  const hits = sel => __SEED.dom.filter(e => sel.split(",").map(x => x.trim()).some(x => (e.match || []).includes(x)));
  document.querySelector = sel => { const e = hits(sel)[0]; return e ? elementOf(e) : null; };
  document.querySelectorAll = sel => hits(sel).map(elementOf);
  document.getElementById = id => document.querySelector("#" + id);
  globalThis.getComputedStyle = el => ({ opacity: String(el.__opacity) });
}
window.__store = {
  getState: () => __state,
  subscribe: (fn) => { __subs.add(fn); return () => __subs.delete(fn); },
  dispatch: (a) => {
    __log.dispatched.push(JSON.parse(JSON.stringify(a)));
    if (__SEED.frozen) __state.entities.canvasWidgets = JSON.parse(JSON.stringify(__state.entities.canvasWidgets));
    const cw = __state.entities.canvasWidgets;
    const pageList = __state.entities.pageList;
    if (a.type === "BATCH_UPDATE_WIDGET_PROPERTY") {
      const w = cw[a.payload.widgetId];
      if (w) for (const [k, v] of Object.entries(JSON.parse(JSON.stringify(a.payload.updates.modify || {})))) __setPath(w, k, v);
    } else if (a.type === "WIDGET_DELETE_TAB_CHILD") {
      // deleteTabChildSaga: `widgetId` is the tab's canvas, `index` its position in the ordered
      // tabs. The last tab is never deleted.
      const tab = cw[a.payload.widgetId];
      const tabs = tab && cw[tab.parentId];
      if (tabs && tabs.tabsObj) {
        const ordered = Object.values(tabs.tabsObj).sort((x, y) => x.index - y.index);
        if (ordered.length > 1) {
          tabs.tabsObj = Object.fromEntries(ordered.filter((_, i) => i !== a.payload.index).map((t, i) => [t.id, { ...t, index: i }]));
          tabs.children = (tabs.children || []).filter(c => c !== tab.widgetId);
          delete cw[tab.widgetId];
        }
      }
    } else if (a.type === "WIDGET_ADD_NEW_TAB_CHILD") {
      const tabs = cw[a.payload.widgetId];
      const id = "tab_new" + (__n++), canvas = "canvas_" + id;
      cw[canvas] = { widgetId: canvas, widgetName: canvas, type: "CANVAS_WIDGET", parentId: tabs.widgetId, children: [] };
      tabs.children = [...(tabs.children || []), canvas];
      tabs.tabsObj = { ...tabs.tabsObj, [id]: { id, index: Object.keys(tabs.tabsObj).length, label: "Tab " + __n, widgetId: canvas, isVisible: true } };
    } else if (a.type === "UPDATE_WIDGET_NAME_INIT") {
      // updateWidgetNameSaga (takeLatest): the server refactors by NAME, so it renames every
      // widget that has the old one; a name in use is refused.
      clearTimeout(__pending.rename);
      const oldName = (cw[a.payload.id] || {}).widgetName, newName = a.payload.newName;
      __pending.rename = setTimeout(() => {
        const now = __state.entities.canvasWidgets;
        if (Object.values(now).some(w => w.widgetName === newName)) return;
        for (const w of Object.values(now)) if (w.widgetName === oldName) w.widgetName = newName;
        __notify();
      }, 30);
    } else if (a.type === "CREATE_PAGE_INIT") {
      // takeLeading: a create dispatched while another runs is dropped.
      if (!__pending.createPage) {
        __pending.createPage = setTimeout(() => {
          __pending.createPage = null;
          const id = "newpage" + (__n++);
          if ((__SEED.rejectPages || []).includes(a.payload.name)) return;
          __state.entities.pageList = { currentPageId: pageList.currentPageId, applicationId: pageList.applicationId,
            pages: [...__state.entities.pageList.pages, { pageId: id, basePageId: id, pageName: a.payload.name }] };
          __notify();
        }, 30);
      }
    } else if (["DELETE_PAGE_INIT", "DELETE_ACTION_INIT", "DELETE_JS_ACTION_INIT", "DELETE_DATASOURCE_INIT"].includes(a.type)) {
      const id = a.payload.id;
      // These sagas are takeLatest: a second one cancels the first before the editor shows it.
      clearTimeout(__pending[a.type]);
      const t = setTimeout(() => {
        const e = __state.entities;
        if ((__SEED.undeletable || []).includes(id)) return;
        if (a.type === "DELETE_PAGE_INIT") e.pageList = { ...e.pageList, pages: e.pageList.pages.filter(p => p.pageId !== id) };
        if (a.type === "DELETE_ACTION_INIT") e.actions = e.actions.filter(x => x.config.id !== id);
        if (a.type === "DELETE_JS_ACTION_INIT") e.jsActions = e.jsActions.filter(x => x.config.id !== id);
        if (a.type === "DELETE_DATASOURCE_INIT") e.datasources = { list: e.datasources.list.filter(x => x.id !== id) };
        __notify();
      }, 30);
      __pending[a.type] = t;
    } else if (a.type === "CREATE_JS_ACTION_INIT") {
      // The editor then opens the new object, which means opening its page.
      const r = a.payload.request;
      setTimeout(() => {
        const e = __state.entities;
        e.jsActions = [...(e.jsActions || []), { config: { id: "newjs" + (__n++), name: r.name, pageId: r.pageId, body: r.body, actions: r.actions } }];
        __notify();
        setTimeout(() => { e.pageList = { ...e.pageList, currentPageId: r.pageId }; __notify(); }, 30);
      }, 30);
    } else if (["FETCH_ACTIONS_INIT", "FETCH_MODULE_ENTITIES_INIT", "FETCH_WORKFLOW_ACTIONS_INIT"].includes(a.type)) {
      // The refetch replaces every query config with the server's copy, a moment later.
      setTimeout(() => {
        const known = new Set((__state.entities.actions || []).map(x => x.config.id));
        const created = Object.entries(__server.actions).filter(([id]) => !known.has(id)).map(([id, config]) => ({ config: { ...config, id } }));
        __state.entities.actions = [...(__state.entities.actions || []).map(x => ({ ...x, config: { ...x.config, ...(__server.actions[x.config.id] || {}) } })), ...created];
        __notify();
      }, 40);
    } else if (a.type === "FETCH_PAGE_INIT" && __server.dsl) {
      setTimeout(() => {
        __state.entities.canvasWidgets = __flatten(__server.dsl);
        if (__SEED.frozen) __freeze(__state.entities.canvasWidgets);
        __notify();
      }, 30);
    } else if (a.type === "WIDGET_ADD_CHILD") {
      const p = a.payload;
      const defaults = JSON.parse(JSON.stringify((__SEED.defaults || {})[p.type] || {}));
      cw[p.newWidgetId] = {
        dynamicBindingPathList: [], dynamicTriggerPathList: [],
        ...defaults,
        widgetId: p.newWidgetId, type: p.type, parentId: p.widgetId,
        widgetName: p.type.split("_")[0].toLowerCase() + (__n++),
        leftColumn: p.leftColumn, topRow: p.topRow,
        rightColumn: p.leftColumn + p.columns, bottomRow: p.topRow + p.rows,
      };
      const parent = cw[p.widgetId];
      if (parent) parent.children = [...(parent.children || []), p.newWidgetId];
      // `__SEED.classicChildren[type]` lists the widgets a blueprint creates inside it (a modal's
      // close/cancel buttons); "${self}" in a string prop is the new widget's auto name.
      const self = cw[p.newWidgetId];
      ((__SEED.classicChildren || {})[p.type] || []).forEach((k, i) => {
        const id = p.newWidgetId + "_k" + i;
        const props = JSON.parse(JSON.stringify(k.props || {}).split("${self}").join(self.widgetName));
        cw[id] = { dynamicBindingPathList: [], dynamicTriggerPathList: [], ...props,
                   widgetId: id, type: k.type, parentId: self.widgetId, widgetName: k.type.split("_")[0] + i };
        self.children = [...(self.children || []), id];
      });
    } else if (a.type === "ANVIL_ADD_NEW_WIDGET") {
      // Minimal emulation of the Anvil addition saga: the widget is created under the highlight's
      // canvas (a detached one under "0", outside any layout) and listed in a new row at
      // `rowIndex` of the layout named by `layoutOrder`. `__SEED.anvilChildren[type]` lists the
      // child widgets a blueprint creates inside it (a Card's Zone), named as given.
      const { newWidget: nw, highlight: h } = a.payload;
      const mk = (id, type, parentId, name) => {
        const d = JSON.parse(JSON.stringify((__SEED.defaults || {})[type] || {}));
        // Like the editor: the default name prefix plus the first number not in use.
        const taken = new Set(Object.values(cw).map(x => x.widgetName));
        let auto = null;
        for (let n = 1; !auto; n++) if (!taken.has((d.widgetName || type.split("_")[0]) + n)) auto = (d.widgetName || type.split("_")[0]) + n;
        cw[id] = {
          dynamicBindingPathList: [], dynamicTriggerPathList: [], ...d,
          widgetId: id, type, parentId, children: [],
          widgetName: name || auto,
        };
        if (cw[parentId]) cw[parentId].children = [...(cw[parentId].children || []), id];
        return cw[id];
      };
      const parentId = nw.detachFromLayout ? "0" : h.canvasId;
      const w = mk(nw.newWidgetId, nw.type, parentId);
      if (!nw.detachFromLayout) {
        let level = cw[parentId].layout, node = null;
        for (const lid of h.layoutOrder) { node = level.find(l => l.layoutId === lid); level = node.layout; }
        node.layout.splice(h.rowIndex, 0, { layoutId: "row_" + w.widgetId, layoutType: "ALIGNED_WIDGET_ROW", insertChild: true,
          layout: [{ widgetId: w.widgetId, widgetType: w.type, alignment: h.alignment }] });
      } else {
        w.layout = [{ layoutId: "col_" + w.widgetId, layoutType: "ALIGNED_LAYOUT_COLUMN", isDropTarget: true, layout: [] }];
      }
      const kids = ((__SEED.anvilChildren || {})[nw.type] || []).map((k, i) => {
        const c = mk(w.widgetId + "_c" + i, k.type, w.widgetId, k.widgetName);
        c.layout = [{ layoutId: "lz_" + c.widgetId, layoutType: "ZONE", isDropTarget: true, layout: [] }];
        return c;
      });
      if (kids.length) {
        w.layout = [{ layoutId: "col_" + w.widgetId, layoutType: "WIDGET_COLUMN", isDropTarget: false,
          layout: kids.map(c => ({ widgetId: c.widgetId, widgetType: c.type, alignment: "start" })) }];
      }
    } else if (a.type === "ANVIL_SECTION_ZONES_UPDATE") {
      // Emulates updateZonesCountOfSectionSaga (sectionSagas.ts): fewer zones merge the last
      // zones into the one before them (their widgets move there); more zones are appended
      // empty (named from `__SEED.newZoneNames` when given). Then an even split and zoneCount.
      // Like the reducer, the result is a new canvasWidgets object.
      const next = JSON.parse(JSON.stringify(cw));
      const { sectionWidgetId: sid, zoneCount: n } = a.payload;
      const sec = next[sid];
      const order = () => sec.layout[0].layout.map(e => e.widgetId);
      while (order().length > n) {
        const o = order();
        const from = next[o[o.length - 1]], into = next[o[o.length - 2]];
        into.layout[0].layout.push(...from.layout[0].layout);
        into.children = [...(into.children || []), ...(from.children || [])];
        for (const c of from.children || []) next[c].parentId = into.widgetId;
        sec.layout[0].layout = sec.layout[0].layout.filter(e => e.widgetId !== from.widgetId);
        sec.children = sec.children.filter(c => c !== from.widgetId);
        delete next[from.widgetId];
      }
      const names = [...(__SEED.newZoneNames || [])];
      for (let k = 0; order().length < n; k++) {
        const id = sid + "_z" + k;
        const taken = new Set(Object.values(next).map(x => x.widgetName));
        let name = names.shift();
        for (let m = 1; !name; m++) if (!taken.has("Zone" + m)) name = "Zone" + m;
        next[id] = { widgetId: id, widgetName: name, type: "ZONE_WIDGET", parentId: sid, children: [],
          dynamicBindingPathList: [], dynamicTriggerPathList: [],
          layout: [{ layoutId: "lz_" + id, layoutType: "ZONE", isContainer: true, isDropTarget: true, isPermanent: true, layout: [] }] };
        sec.children.push(id);
        sec.layout[0].layout.push({ widgetId: id, widgetType: "ZONE_WIDGET", alignment: "start" });
      }
      sec.spaceDistributed = {};
      order().forEach((z, i) => {
        const share = i < n - 1 ? Math.floor(12 / n) : 12 - Math.floor(12 / n) * (n - 1);
        next[z].flexGrow = share;
        sec.spaceDistributed[z] = share;
      });
      sec.zoneCount = n;
      __state.entities.canvasWidgets = next;
    } else if (a.type === "ANVIL_SPACE_DISTRIBUTION_UPDATE") {
      // Emulates reDistributeZoneSpaces (anvilSpaceDistributionSagas.ts): the section is the
      // first listed zone's parent; each of its zones takes its listed share as flexGrow.
      const dist = a.payload.zonesDistributed;
      const sid0 = (cw[Object.keys(dist)[0]] || {}).parentId || "0";
      // Like the saga, nothing to write when every zone already has its share: the state
      // object stays the same.
      const sec0 = cw[sid0] || {};
      const unchanged = (sec0.children || []).every(z => !dist[z]
        || (cw[z] && cw[z].flexGrow === dist[z] && (sec0.spaceDistributed || {})[z] === dist[z]));
      if (unchanged) { for (const fn of __subs) fn(); return a; }
      const next = JSON.parse(JSON.stringify(cw));
      const sid = sid0;
      const sec = next[sid];
      sec.spaceDistributed = {};
      for (const z of sec.children || []) {
        if (next[z] && dist[z]) next[z].flexGrow = dist[z];
        sec.spaceDistributed[z] = next[z] && next[z].flexGrow;
      }
      __state.entities.canvasWidgets = next;
    } else if (a.type === "ANVIL_MOVE_WIDGET") {
      // Emulates moveWidgetsSaga (anvilDraggingSagas): take each widget out of its parent (an
      // emptied non-permanent layout goes with it), list it at `rowIndex` of the layout named by
      // `layoutOrder` (in a new row, or as a plain entry when dropped on a section), and delete
      // an emptied zone that was its section's only zone, with the section.
      const next = JSON.parse(JSON.stringify(cw));
      const { highlight: h, movedWidgets, dragMeta } = a.payload;
      const prune = (layouts, id) => (layouts || []).map(l => {
        const kept = (l.layout || []).filter(e => !(e && !e.layoutId && e.widgetId === id));
        const inner = kept.map(e => (e && e.layoutId ? prune([e], id)[0] : e)).filter(Boolean);
        const out = { ...l, layout: inner };
        return out.isPermanent || out.layout.length ? out : null;
      }).filter(Boolean);
      for (const m of movedWidgets) {
        const w = next[m.widgetId];
        const prev = next[w.parentId];
        if (prev) {
          prev.children = (prev.children || []).filter(c => c !== w.widgetId);
          prev.layout = prune(prev.layout, w.widgetId);
        }
        w.parentId = h.canvasId;
        const p = next[h.canvasId];
        p.children = [...(p.children || []), w.widgetId];
        let level = p.layout, node = null;
        for (const lid of h.layoutOrder) { node = level.find(l => l.layoutId === lid); level = node.layout; }
        const entry = { widgetId: w.widgetId, widgetType: w.type, alignment: h.alignment };
        node.layout.splice(h.rowIndex, 0, dragMeta.draggedOn === "SECTION" ? entry
          : { layoutId: "mrow_" + w.widgetId, layoutType: "ALIGNED_WIDGET_ROW", insertChild: true, layout: [entry] });
        const zone = next[m.parentId];
        const section = zone && next[zone.parentId];
        if (zone && zone.type === "ZONE_WIDGET" && !(zone.children || []).length && section
            && (section.children || []).length === 1) {
          delete next[zone.widgetId];
          const holder = next[section.parentId];
          if (holder) {
            holder.children = (holder.children || []).filter(c => c !== section.widgetId);
            holder.layout = prune(holder.layout, section.widgetId);
          }
          delete next[section.widgetId];
        }
      }
      __state.entities.canvasWidgets = next;
    } else if (a.type === "UPDATE_JS_ACTION_BODY_INIT") {
      // The reducer takes the body at once; the save (handleUpdateJSCollectionBody) is debounced
      // 100 ms across ALL JS objects, so of two dispatches in a row only the last is saved. Then
      // the evaluation re-parses the functions, for objects of the open page only.
      const { id, body } = a.payload;
      const put = config => { __state.entities.jsActions = __state.entities.jsActions.map(j => j.config.id === id ? { ...j, config: { ...j.config, ...config } } : j); };
      const col = (__state.entities.jsActions || []).find(j => j.config && j.config.id === id);
      if (col) {
        put({ body });
        clearTimeout(__pending.jsBody);
        __pending.jsBody = setTimeout(() => {
          if ((__SEED.jsSaveFails || []).includes(id)) return;
          const saved = __server.js.find(c => c.id === id);
          if (saved) saved.body = body;
          if (!col.config.pageId || col.config.pageId === __state.entities.pageList.currentPageId) {
            const names = [...body.matchAll(/^\s*(?:async\s+)?([A-Za-z_$][\w$]*)\s*\(/gm)].map(m => m[1]);
            put({ actions: names.map(name => ({ name })) });
          }
          __notify();
        }, 100);
      }
    } else if (a.type === "CREATE_APPLICATION_INIT" && (__SEED.createdApp || __SEED.createError)) {
      // Emulates createApplicationSaga: CREATE_APPLICATION_SUCCESS appends the created app to
      // applicationList, then the editor opens an app (`openedApp`, default the created one)
      // and the URL follows it; CREATE_APPLICATION_ERROR sets createApplicationError.
      // `editorStaysStale`: the URL moves to the created app but the store loads no app (seen
      // live after creating from a deleted app's editor).
      setTimeout(() => {
        const apps = __state.ui.applications;
        if (__SEED.createError) {
          __state.ui.applications = { ...apps, createApplicationError: __SEED.createError };
        } else {
          const created = JSON.parse(JSON.stringify(__SEED.createdApp));
          const opened = JSON.parse(JSON.stringify(__SEED.openedApp || __SEED.createdApp));
          __state.ui.applications = { ...apps, applicationList: [...(apps.applicationList || []), created],
            currentApplication: __SEED.editorStaysStale ? null : opened };
          document.location.href = __urlFor(__SEED.editorStaysStale ? created : opened);
        }
        for (const fn of __subs) fn();
      }, 30);
    } else if (a.type === "WIDGET_SINGLE_DELETE" && __state.ui.applications.currentApplication
               && ((__state.ui.applications.currentApplication.applicationDetail || {}).appPositioning || {}).type === "ANVIL") {
      // Emulates deleteSaga on an Anvil page: the widget and its subtree go, the parent drops it
      // from children and layout (an emptied non-permanent layout goes with it). A new object.
      const next = JSON.parse(JSON.stringify(cw));
      const { widgetId: id } = a.payload;
      if (!(__SEED.undeletable || []).includes(id) && next[id]) {
        const drop = x => { for (const c of (next[x] && next[x].children) || []) drop(c); delete next[x]; };
        const parent = next[next[id].parentId];
        drop(id);
        if (parent) {
          const prune = layouts => (layouts || []).map(l => {
            const inner = (l.layout || []).filter(e => !(e && !e.layoutId && e.widgetId === id))
              .map(e => (e && e.layoutId ? prune([e])[0] : e)).filter(Boolean);
            const o = { ...l, layout: inner };
            return o.isPermanent || o.layout.length ? o : null;
          }).filter(Boolean);
          parent.children = (parent.children || []).filter(c => c !== id);
          parent.layout = prune(parent.layout);
        }
      }
      __state.entities.canvasWidgets = next;
    } else if (a.type === "RUN_QUERY_MODULE_INSTANCE_INIT") {
      // Emulates the editor running a query-module instance: its public action gets the result.
      const pub = (__state.entities.moduleInstanceEntities.actions || [])
        .find(x => x.config.moduleInstanceId === a.payload.id && x.config.isPublic);
      const rows = (__SEED.instanceRunResults || {})[a.payload.id];
      if (pub && rows) setTimeout(() => { pub.data = { body: rows, isExecutionSuccess: true }; pub.isLoading = false; }, 30);
    } else if (a.type === "UPDATE_LAYOUT" && __state.ui.editor.currentModuleId && __SEED.editorSaves !== false) {
      // Emulates the package module editor: take the widgets, save the module layout (debounced),
      // then refresh the module entity with the saved DSL.
      const widgets = JSON.parse(JSON.stringify(a.payload.widgets));
      __state.entities.canvasWidgets = widgets;
      const mid = __state.ui.editor.currentModuleId;
      const mod = __state.entities.modules[mid];
      const build = id => { const n = { ...widgets[id] }; if (Array.isArray(n.children)) n.children = n.children.map(build); return n; };
      setTimeout(() => {
        const dsl = build("0");
        const mc = (dsl.children || []).find(c => c.type === "MODULE_CONTAINER_WIDGET");
        if (mc) for (const k of ["inputsForm", "outputsForm", "onInputChangeConfig", "dynamicTriggerPathList"]) delete mc[k];
        __log.fetches.push({ url: `/api/v1/layouts/${mod.layouts[0].id}/modules/${mid}?packageId=${mod.packageId}`, method: "PUT", body: { dsl } });
        __state.entities.modules = { ...__state.entities.modules, [mid]: { ...mod, layouts: [{ ...mod.layouts[0], dsl }] } };
        for (const fn of __subs) fn();
      }, 50);
    }
    if (__SEED.frozen) __freeze(__state.entities.canvasWidgets);
    for (const fn of __subs) fn();
    return a;
  },
};
globalThis.fetch = async (url, opts = {}) => {
  let body = opts.body;
  try { body = body ? JSON.parse(body) : body; } catch (e) {}
  __log.fetches.push({ url, method: opts.method || "GET", body });
  const __ok = data => { const p = { responseMeta: { status: 200, success: true }, data }; return { status: 200, ok: true, json: async () => p, text: async () => JSON.stringify(p) }; };
  if (opts.method === "PUT" && /\/api\/v1\/layouts\//.test(url) && body && body.dsl) {
    // The server refuses a page where a registered binding path holds no binding.
    const get = (o, key) => key.replace(/\[(\d+)\]/g, ".$1").split(".").reduce((v, k) => (v == null ? v : v[k]), o);
    const bad = n => (n.dynamicBindingPathList || []).filter(({ key }) => { const v = get(n, key); return v === undefined || (typeof v === "string" && !v.includes("{{")); })
      .map(({ key }) => `${n.widgetName}.${key}`).concat(...(n.children || []).map(bad));
    const wrong = bad(body.dsl);
    if (wrong.length) {
      const p = { responseMeta: { status: 400, success: false, error: { code: "AE-APP-4022", message: "Binding path in the widget not found: " + wrong.join(", ") } } };
      return { status: 400, ok: false, json: async () => p, text: async () => JSON.stringify(p) };
    }
    __server.dsl = body.dsl;
  }
  const __act = opts.method === "PUT" && url.match(/\/api\/v1\/actions\/([^/?]+)$/);
  if (__act && body) __server.actions[__act[1]] = body;
  if ((opts.method || "GET") === "GET" && /\/api\/v1\/collections\/actions\?/.test(url) && !(__SEED.responses || []).some(r => url.includes(r.match))) return __ok(__server.js);
  if (__SEED.serveLiveDsl && /\/api\/v1\/pages\/[^/?]+/.test(url) && (opts.method || "GET") === "GET") {
    // The server's copy of the page is the live store: as if the editor's own save had landed.
    const cw = __state.entities.canvasWidgets;
    const nest = id => { const n = { ...cw[id] }; n.children = (n.children || []).filter(c => cw[c]).map(nest); return n; };
    const payload = { responseMeta: { status: 200, success: true }, data: { layouts: [{ dsl: nest("0") }] } };
    return { status: 200, ok: true, json: async () => payload, text: async () => JSON.stringify(payload) };
  }
  const hit = (__SEED.responses || []).find(r => url.includes(r.match) && (!r.method || r.method === (opts.method || "GET")));
  const status = hit ? (hit.status || 200) : 200;
  // `raw` answers with that text as the body (e.g. "" for an empty 200): json() then fails.
  if (hit && typeof hit.raw === "string") return { status, ok: status < 300, json: async () => JSON.parse(hit.raw), text: async () => hit.raw };
  // `bodies` answers successive calls in order (the last one repeats).
  const payload = !hit ? { responseMeta: { status: 200, success: true }, data: {} }
    : hit.bodies ? (hit.bodies.length > 1 ? hit.bodies.shift() : hit.bodies[0]) : hit.body;
  if (opts.method === "POST" && url === "/api/v1/actions" && payload && payload.data && payload.data.id) __server.actions[payload.data.id] = { ...body, ...payload.data };
  return { status, ok: status < 300, json: async () => payload, text: async () => JSON.stringify(payload) };
};
"""

RUNNER_JS = r"""
const fs = require("fs");
const __SEED = JSON.parse(fs.readFileSync(process.argv[2], "utf8"));
const __script = fs.readFileSync(process.argv[3], "utf8");
%ENV%
(async () => {
  let result, error = null;
  try { result = await eval(__script); } catch (e) { error = String(e && e.stack || e); }
  process.stdout.write(JSON.stringify({
    result, error,
    widgets: __state.entities.canvasWidgets,
    dispatched: __log.dispatched, fetches: __log.fetches,
    responses: __SEED.responses || [],
    jsSaved: Object.fromEntries(__server.js.map(c => [c.id, c.body])),
    pages: __state.entities.pageList.pages.map(p => p.pageName),
    actionPaths: Object.fromEntries((__state.entities.actions || []).map(x => [x.config.id, (x.config.actionConfiguration || {}).path])),
  }));
  process.exit(0);
})();
""".replace("%ENV%", FAKE_ENV_JS)


def root_widget(children=()):
    return {"widgetId": "0", "widgetName": "MainContainer", "type": "CANVAS_WIDGET",
            "parentId": None, "children": list(children),
            "dynamicBindingPathList": [], "dynamicTriggerPathList": []}


class FakeClient:
    """Drop-in for BiDiClient.run_snippet that evaluates in Node against `seed`."""

    def __init__(self, seed):
        self.seed = seed
        self.calls = []
        self.last = None
        self.ws = None
        self.navigations = []

    async def connect(self):
        return None

    async def reset(self):
        return None

    async def navigate(self, url):
        """A full page load of `url`: the store then looks like `seed["afterNavigate"]` (merged
        into the seed), or stays as it was."""
        self.navigations.append(url)
        self.seed = {**self.seed, **(self.seed.get("afterNavigate") or {}), "url": url}

    async def run_snippet(self, snippet, json_constants=None, js_helpers=None, wait_for_save=False, timeout=None):
        script = build_snippet_script(snippet, json_constants, js_helpers, wait_for_save)
        with tempfile.TemporaryDirectory() as tmp:
            seed_path = Path(tmp) / "seed.json"
            script_path = Path(tmp) / "script.js"
            runner_path = Path(tmp) / "runner.js"
            seed_path.write_text(json.dumps(self.seed), encoding="utf-8")
            script_path.write_text(script, encoding="utf-8")
            runner_path.write_text(RUNNER_JS, encoding="utf-8")
            proc = subprocess.run(
                ["node", str(runner_path), str(seed_path), str(script_path)],
                capture_output=True, text=True, encoding="utf-8", timeout=60,
            )
        if proc.returncode != 0 or not proc.stdout:
            raise RuntimeError(f"node failed: {proc.stderr[-2000:]}")
        out = json.loads(proc.stdout)
        if out.get("error"):
            raise RuntimeError(out["error"])
        # Carry the mutated store into the next call, like a live editor would; `bodies` sequences
        # carry on too, as a server's answers would.
        self.seed = {**self.seed, "widgets": out["widgets"], "responses": out["responses"]}
        self.calls.append(out)
        self.last = out
        return out["result"]

    def persisted_dsl(self):
        """The DSL tree of the last layout PUT across all calls (or None)."""
        for call in reversed(self.calls):
            for f in reversed(call["fetches"]):
                if f["method"] == "PUT" and "/api/v1/layouts/" in f["url"]:
                    return f["body"]["dsl"]
        return None


def find_node(tree, widget_id):
    if tree is None:
        return None
    if tree.get("widgetId") == widget_id:
        return tree
    for c in tree.get("children") or []:
        hit = find_node(c, widget_id)
        if hit:
            return hit
    return None


def keys(path_list):
    return sorted(p["key"] for p in (path_list or []))
