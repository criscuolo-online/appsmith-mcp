// Table column helpers shared by manage_table_columns and connect_widget_data. Constants:
// COLUMN_PROPS (the column properties the editor knows), COLUMN_EVENTS (columnType -> its event).
const sanitizeId = id => String(id).replace(/[^a-zA-Z0-9_]/g, "_");
// Ids that carry no meaning for the reader: `id`, `id_x`, `x_id` (case-insensitive). Hidden
// by default so a freshly generated table doesn't show raw key columns.
const looksLikeId = id => /^id$/i.test(id) || /^id[_A-Z]/.test(id) || /_id$/i.test(id);
const NUMERIC_TYPES = ["number", "currency"];
const hasBinding = v => typeof v === "string" && /\{\{/.test(v);
// `currentRow` only exists inside a map over processedTableData: a caller naturally writes
// `{{ currentRow.banido ? 'Reativar' : 'Inativar' }}`, which would otherwise show as literal text.
const wrapCell = (tableName, val) => {
    if (!hasBinding(val) || !/currentRow/.test(val)) return val;              // static, or the same for every row
    if (/processedTableData/.test(val) && /\.map\s*\(/.test(val)) return val; // already wrapped
    const inner = val.trim().replace(/^\{\{/, "").replace(/\}\}$/, "").trim();
    return `{{ ${tableName}.processedTableData.map((currentRow, currentIndex) => ( ${inner} )) }}`;
};
// Apply a caller's column spec (friendly names or the editor's own) to column `c`, in place.
// Returns what was left out: [{ keys, reason }].
const applyColumnSpec = (tableName, c, spec) => {
    const FRIENDLY = { align: "horizontalAlignment", dateInputFormat: "inputFormat", dateOutputFormat: "outputFormat" };
    const unknown = [], neverFires = [];
    const typeBefore = c.columnType;
    if (spec.columnType != null) c.columnType = spec.columnType;
    if (c.columnType !== typeBefore) {
        if (NUMERIC_TYPES.includes(c.columnType)) c.horizontalAlignment = "RIGHT";
        if (c.columnType === "currency") {
            c.decimals = 2;
            if (!c.currencyCode || c.currencyCode === "USD") c.currencyCode = "BRL";  // USD is only Appsmith's default
        }
    }
    for (const [key, value] of Object.entries(spec)) {
        if (key === "id" || key === "columnType" || value == null) continue;
        if (key === "hidden") {
            c.isVisible = hasBinding(value) ? `{{ !(${value.trim().replace(/^\{\{/, "").replace(/\}\}$/, "").trim()}) }}` : !value;
        } else if (key === "editable") {
            c.isEditable = !!value;
            c.isCellEditable = hasBinding(value) ? wrapCell(tableName, value) : !!value;
        } else if (/^on[A-Z]/.test(key)) {
            const event = COLUMN_EVENTS[c.columnType];
            if (event && event !== key) neverFires.push(key); else c[key] = value;
        } else if (FRIENDLY[key] || COLUMN_PROPS.includes(key)) {
            c[FRIENDLY[key] || key] = wrapCell(tableName, value);
        } else unknown.push(key);
    }
    const skipped = [];
    if (unknown.length) skipped.push({ keys: unknown, reason: "not a column property" });
    if (neverFires.length) skipped.push({ keys: neverFires, reason: `a '${c.columnType}' column only fires ${COLUMN_EVENTS[c.columnType]}` });
    return skipped;
};
// The path lists for the final columns: every handler is a trigger, every other {{ }} is a binding,
// and a binding on a property with a visual control also needs that control's "JS" toggle.
const COLUMN_UI_PROPS = ["buttonColor", "menuColor", "textColor", "cellBackground", "buttonVariant",
    "menuVariant", "isDisabled", "isCompact", "isCellVisible", "isVisible", "isCellEditable",
    "allowCellWrapping", "horizontalAlignment", "verticalAlignment", "textSize", "fontStyle",
    "iconName", "borderRadius", "boxShadow"];
const columnPathLists = (lists, primary) => {
    const others = list => (list || []).filter(p => !/^primaryColumns\./.test(p.key));
    const out = {
        dynamicBindingPathList: others(lists.dynamicBindingPathList),
        dynamicTriggerPathList: others(lists.dynamicTriggerPathList),
        dynamicPropertyPathList: others(lists.dynamicPropertyPathList),
    };
    for (const [id, column] of Object.entries(primary)) {
        const walk = (value, path, name) => {
            if (Array.isArray(value)) { value.forEach((v, i) => walk(v, `${path}[${i}]`, name)); return; }
            if (value && typeof value === "object") { for (const [k, v] of Object.entries(value)) walk(v, `${path}.${k}`, k); return; }
            if (typeof value !== "string" || !value.trim()) return;
            if (/^on[A-Z]/.test(name)) out.dynamicTriggerPathList.push({ key: path });
            else if (hasBinding(value)) out.dynamicBindingPathList.push({ key: path });
        };
        for (const [k, v] of Object.entries(column || {})) walk(v, `primaryColumns.${id}.${k}`, k);
        for (const k of COLUMN_UI_PROPS) if (hasBinding(column[k])) out.dynamicPropertyPathList.push({ key: `primaryColumns.${id}.${k}` });
    }
    return out;
};
// A column the user dragged in the editor has its width here, and this one wins over `width`.
const columnWidths = (widget, specs) => {
    const map = { ...(widget.columnWidthMap || {}) };
    for (const spec of specs) if (spec.width != null && sanitizeId(spec.id) in map) map[sanitizeId(spec.id)] = spec.width;
    return map;
};
