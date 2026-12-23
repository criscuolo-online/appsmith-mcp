(async () => {
    const store = window.__store;
    /*@include _live_widget*/
    /*@include _table_columns*/
    const cw = window.__store.getState().entities.canvasWidgets || {};
    // A widget id or, failing that, a unique widget name.
    const named = Object.values(cw).filter(x => x && x.widgetName === WIDGET_ID);
    const WID = cw[WIDGET_ID] ? WIDGET_ID : (named.length === 1 ? named[0].widgetId : WIDGET_ID);
    const w = cw[WID];
    if (!w) return { error: `widget ${WIDGET_ID} not found` };
    if (w.type !== "TABLE_WIDGET_V2") return { error: `widget is ${w.type}, not TABLE_WIDGET_V2` };

    const primary = { ...(w.primaryColumns || {}) };
    // `derivedColumns` holds the user-added (non-data) columns. A data-bound table regenerates
    // primaryColumns from tableData on save, dropping any added column that ISN'T a derived
    // column — so every column we add here must be marked isDerived + mirrored into derivedColumns.
    const derived = { ...(w.derivedColumns || {}) };
    let order = [...(w.columnOrder || Object.keys(primary))];
    let enableRowLevelEdit = false;
    const widgetName = w.widgetName;
    const escape = s => String(s).replace(/"/g, '\\"');
    const BUTTON_TYPES = ["button", "iconButton", "menuButton"];

    const buildColumn = (col, index) => {
        const id = col.id;
        const label = col.label || id;
        // An onClick (or an explicit button-family columnType) makes this an action column.
        const columnType = col.columnType || (col.onClick ? "button" : "text");
        const isButton = BUTTON_TYPES.includes(columnType);
        const base = {
            allowCellWrapping: false, allowSameOptionsInNewRow: true,
            index, width: 150, originalId: id, id: sanitizeId(id), alias: id,
            // Numeric columns align right and id-ish ones start hidden, unless the spec says otherwise.
            horizontalAlignment: NUMERIC_TYPES.includes(columnType) ? "RIGHT" : "LEFT", verticalAlignment: "CENTER",
            columnType, textColor: "", textSize: "0.875rem", fontStyle: "REGULAR",
            enableFilter: true, enableSort: true,
            isVisible: !looksLikeId(id), isDisabled: false,
            isCellEditable: false, isEditable: false, isCellVisible: true,
            // Columns added through this tool are custom columns: mark them derived so the
            // table keeps them instead of regenerating the column set from tableData.
            isDerived: true, label, isSaveVisible: true, isDiscardVisible: true,
            sticky: "", validation: {},
            currencyCode: "BRL", decimals: columnType === "currency" ? 2 : 0, thousandSeparator: true, notation: "standard",
        };
        if (isButton) {
            // Action columns render a button/menu that fires onClick — no data computedValue.
            // columnType must be a button family for onClick to be treated as a trigger (a text
            // column's onClick is evaluated as data → "Data fields cannot execute framework
            // actions"). onClick is also registered in dynamicTriggerPathList below.
            base.computedValue = "";
            base.buttonLabel = label;
            base.buttonVariant = "PRIMARY";
        } else {
            // A derived data-mirror column: pull the field's value per row. The empty-table
            // fallback MUST be `[]` — a bare identifier (e.g. `: produto`) throws
            // `ReferenceError: <col> is not defined` on every empty load, littering the debugger
            // with per-column errors that vanish once data arrives (so they look intermittent).
            base.computedValue = `{{(() => { const tableData = ${widgetName}.processedTableData || []; return tableData.length > 0 ? tableData.map((currentRow, currentIndex) => (currentRow["${escape(id)}"])) : [] })()}}`;
        }
        for (const skipped of applyColumnSpec(widgetName, base, col)) result.ignored.push({ op: "add", id: base.id, ...skipped });
        return base;
    };

    // An editActions column (inline Save/Discard) is a custom column that drives ROW_LEVEL edit.
    const buildEditActions = (col, index) => {
        const id = col.id;
        return {
            allowCellWrapping: false, allowSameOptionsInNewRow: true,
            index, width: 150, originalId: id, id: sanitizeId(id), alias: id,
            horizontalAlignment: "CENTER", verticalAlignment: "CENTER",
            columnType: "editActions", textColor: "", textSize: "0.875rem", fontStyle: "REGULAR",
            enableFilter: false, enableSort: false,
            isVisible: true, isDisabled: false,
            isCellEditable: false, isEditable: false, isCellVisible: true,
            isDerived: true, label: col.label || "Save / Discard",
            isSaveVisible: true, isDiscardVisible: true,
            // Save button (both label prop names are set for cross-version compatibility).
            saveButtonVariant: "PRIMARY", saveButtonColor: "rgb(3, 179, 101)",
            saveActionLabel: col.saveLabel || "Save", saveButtonLabel: col.saveLabel || "Save",
            saveBorderRadius: "0.375rem", saveIconAlign: "left",
            // Discard button.
            discardButtonVariant: "TERTIARY", discardButtonColor: "rgb(217, 25, 33)",
            discardActionLabel: col.discardLabel || "Discard", discardButtonLabel: col.discardLabel || "Discard",
            discardBorderRadius: "0.375rem", discardIconAlign: "left",
            onSave: col.onSave, onDiscard: col.onDiscard,
            computedValue: "", sticky: "", validation: {},
            currencyCode: "USD", decimals: 0, thousandSeparator: true, notation: "standard",
        };
    };

    const result = { added: [], removed: [], reordered: false, ignored: [], rejected: [] };

    if (Array.isArray(REMOVE) && REMOVE.length) {
        for (const id of REMOVE) {
            const sid = sanitizeId(id);
            if (primary[sid]) { delete primary[sid]; result.removed.push(sid); }
            else result.ignored.push({ op: "remove", id: sid, reason: "no such column" });
            delete derived[sid];
        }
        order = order.filter(id => primary[id]);
    }

    if (Array.isArray(ADD) && ADD.length) {
        for (const col of ADD) {
            const sid = sanitizeId(col.id);
            if (col.columnType === "editActions") {
                // A partial editActions column breaks the whole table, so refuse it unless
                // both handlers are present rather than synthesize half of it.
                if (!col.onSave || !col.onDiscard) {
                    result.rejected.push({
                        op: "add", id: col.id,
                        reason: "editActions column needs both onSave and onDiscard handlers ({{...}} query calls)",
                    });
                    continue;
                }
                enableRowLevelEdit = true;   // ROW_LEVEL save mode is what an editActions column drives
            }
            const built = col.columnType === "editActions" ? buildEditActions(col, order.length) : buildColumn(col, order.length);
            primary[sid] = built;
            derived[sid] = built;
            if (!order.includes(sid)) order.push(sid);
            result.added.push(sid);
        }
    }

    // Seed columns from a known schema when the table has no data yet (a data-bound table only
    // materializes primaryColumns once a row arrives). Builds proper data-mirror columns with the
    // `: []` fallback + binding paths, so the columns exist and render before any interaction.
    if (Array.isArray(FROM_SCHEMA) && FROM_SCHEMA.length) {
        result.seeded = [];
        // Same test as get_render_health's tableColumnFallback: an empty-table fallback that is a
        // bare identifier (what Appsmith's own column generator writes) instead of [].
        const bareFallback = /:\s*([A-Za-z_$][\w$]*)\s*\}\)\(\)\s*\}\}\s*$/;
        for (const col of FROM_SCHEMA) {
            const sid = sanitizeId(col.id);
            if (primary[sid]) {
                // Don't clobber an existing column; only repair a broken fallback, keeping the rest.
                const cv = primary[sid].computedValue;
                const m = typeof cv === "string" && cv.match(bareFallback);
                if (m && !["null", "undefined", "true", "false"].includes(m[1])) {
                    primary[sid] = { ...primary[sid], computedValue: buildColumn(col, 0).computedValue };
                    if (derived[sid]) derived[sid] = { ...derived[sid], computedValue: primary[sid].computedValue };
                    (result.repaired = result.repaired || []).push(sid);
                }
                continue;
            }
            const built = buildColumn(col, order.length);
            primary[sid] = built;
            derived[sid] = built;
            if (!order.includes(sid)) order.push(sid);
            result.seeded.push(sid);
        }
    }

    // Declarative tidy pass: rename/resize/align/hide existing columns in one call, no dotted
    // paths. `configure=[{id,label,width,align,hidden,columnType}]`.
    if (Array.isArray(CONFIGURE) && CONFIGURE.length) {
        result.configured = [];
        for (const col of CONFIGURE) {
            const sid = sanitizeId(col.id);
            if (!primary[sid]) {
                result.ignored.push({ op: "configure", id: sid, reason: "no such column — primaryColumns is only populated once the query has run (use from_schema to seed it)" });
                continue;
            }
            const c = { ...primary[sid] }; // clone — don't mutate the live Redux column object
            primary[sid] = c;
            for (const skipped of applyColumnSpec(widgetName, c, col)) result.ignored.push({ op: "configure", id: sid, ...skipped });
            if (derived[sid]) derived[sid] = c; // keep a derived (added) column mirrored; leave data columns alone
            result.configured.push(sid);
        }
    }

    // Hide every column not named in configure/from_schema — the "show only these" shortcut.
    if (HIDE_UNLISTED) {
        const keep = new Set([...(Array.isArray(CONFIGURE) ? CONFIGURE : []), ...(Array.isArray(FROM_SCHEMA) ? FROM_SCHEMA : [])].map(c => sanitizeId(c.id)));
        result.hidden = [];
        for (const sid of Object.keys(primary)) {
            if (!keep.has(sid) && primary[sid].isVisible !== false) {
                primary[sid] = { ...primary[sid], isVisible: false };
                if (derived[sid]) derived[sid] = primary[sid];
                result.hidden.push(sid);
            }
        }
    }

    if (Array.isArray(REORDER) && REORDER.length) {
        const sanitized = REORDER.map(sanitizeId);
        const known = sanitized.filter(id => primary[id]);
        const missing = Object.keys(primary).filter(id => !known.includes(id));
        order = [...known, ...missing];
        result.reordered = true;
    }
    // Reindex to match the final order.
    let i = 0;
    for (const id of order) {
        if (primary[id]) primary[id] = { ...primary[id], index: i++ };
        if (derived[id]) derived[id] = { ...derived[id], index: primary[id].index };
    }

    // Persist by writing the table node straight into the layout PUT via an override — NOT via a
    // BATCH_UPDATE dispatch. Dispatching kicks off a table saga that transiently resets
    // columnOrder to [] and schedules a debounced autosave, which races and overwrites this write.
    const override = {
        primaryColumns: primary, columnOrder: order, derivedColumns: derived,
        columnWidthMap: columnWidths(w, [...ADD, ...CONFIGURE]), columnUpdatedAt: Date.now(),
        ...columnPathLists(w, primary),
    };
    if (enableRowLevelEdit) override.inlineEditingSaveOption = "ROW_LEVEL";
    const p = await __persistLayout({ overrides: { [WID]: override } });

    const res = { widgetId: WID, columnOrder: order, rowLevelEditEnabled: enableRowLevelEdit, ...result };
    if (p.persisted) {
        res.persisted = true;
        if (await syncLiveWidget(WID, override)) res.note = "the open editor may only redraw the columns on the next page load (refresh_page)";
        else res.warning = STALE_EDITOR;
    } else res.error = p.error || ("save failed: HTTP " + p.status);
    return res;
})()
