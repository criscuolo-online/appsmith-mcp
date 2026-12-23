"""Widget types on responsive (Anvil) pages.

A responsive page renders the WDS widget family (`WDS_*`) plus the Anvil layout widgets
(`SECTION_WIDGET`, `ZONE_WIDGET`). Callers often ask for the classic type they know, so
`resolve_wds_type` translates it the way the editor itself does, and refuses the classic
types that have no automatic translation, with a pointer to what to use instead.
"""

# Copy of `WDS_V2_WIDGET_MAP` (app/client/src/widgets/wds/constants.ts, `release` branch). The
# editor uses it to turn a classic type into its responsive one (suggested widgets). The
# Community Edition's `WDS_EE_WIDGET_MAP` is empty, so it adds nothing here.
CLASSIC_TO_WDS: dict[str, str] = {
    "BUTTON_WIDGET": "WDS_BUTTON_WIDGET",
    "INPUT_WIDGET_V2": "WDS_INPUT_WIDGET",
    "CHECKBOX_WIDGET": "WDS_CHECKBOX_WIDGET",
    "ICON_BUTTON_WIDGET": "WDS_ICON_BUTTON_WIDGET",
    "TEXT_WIDGET": "WDS_PARAGRAPH_WIDGET",
    "TEXT_WIDGET_V2": "WDS_HEADING_WIDGET",
    "TABLE_WIDGET_V2": "WDS_TABLE_WIDGET",
    "CURRENCY_INPUT_WIDGET": "WDS_CURRENCY_INPUT_WIDGET",
    "BUTTON_GROUP_WIDGET": "WDS_TOOLBAR_BUTTONS_WIDGET",
    "PHONE_INPUT_WIDGET": "WDS_PHONE_INPUT_WIDGET",
    "CHECKBOX_GROUP_WIDGET": "WDS_CHECKBOX_GROUP_WIDGET",
    "SWITCH_WIDGET": "WDS_SWITCH_WIDGET",
    "SWITCH_GROUP_WIDGET": "WDS_SWITCH_GROUP_WIDGET",
    "RADIO_GROUP_WIDGET": "WDS_RADIO_GROUP_WIDGET",
    "MENU_BUTTON_WIDGET": "WDS_MENU_BUTTON_WIDGET",
    "MODAL_WIDGET": "WDS_MODAL_WIDGET",
    "STATBOX_WIDGET": "WDS_STATS_WIDGET",
    "KEY_VALUE_WIDGET": "WDS_KEY_VALUE_WIDGET",
    "INLINE_BUTTONS_WIDGET": "WDS_INLINE_BUTTONS_WIDGET",
    "EMAIL_INPUT_WIDGET": "WDS_EMAIL_INPUT_WIDGET",
    "PASSWORD_INPUT_WIDGET": "WDS_PASSWORD_INPUT_WIDGET",
    "NUMBER_INPUT_WIDGET": "WDS_NUMBER_INPUT_WIDGET",
    "MULTILINE_INPUT_WIDGET": "WDS_MULTILINE_INPUT_WIDGET",
    "WDS_SELECT_WIDGET": "WDS_SELECT_WIDGET",
    "WDS_COMBOBOX_WIDGET": "WDS_COMBOBOX_WIDGET",
    "WDS_DATEPICKER_WIDGET": "WDS_DATEPICKER_WIDGET",
    "WDS_CUSTOM_WIDGET": "WDS_CUSTOM_WIDGET",
    "WDS_MULTI_SELECT_WIDGET": "WDS_MULTI_SELECT_WIDGET",
    "WDS_MARKDOWN_WIDGET": "WDS_MARKDOWN_WIDGET",
    "WDS_TAG_GROUP_WIDGET": "WDS_TAG_GROUP_WIDGET",
    "WDS_CHART_WIDGET": "WDS_CHART_WIDGET",
    "WDS_LIST_WIDGET": "WDS_LIST_WIDGET",
    "ZONE_WIDGET": "ZONE_WIDGET",
}

# Classic types with no automatic translation, and what to use instead. Some suggestions are
# types that only some editions register (Business/Enterprise); `list_widget_types` shows what
# the running editor offers.
NO_WDS_EQUIVALENT: dict[str, str] = {
    "CONTAINER_WIDGET": "use a ZONE_WIDGET or WDS_CARD_WIDGET",
    "FORM_WIDGET": "use a ZONE_WIDGET with useAsForm: true",
    "TABS_WIDGET": "use WDS_TABS_WIDGET if your edition registers it",
    "LIST_WIDGET_V2": ("for a list of cards use one WDS_CARD_WIDGET per zone of a section (set_section_zones), or a custom widget that renders the cards; WDS_LIST_WIDGET for a text list "
                       "(WDS_LIST_VIEW_WIDGET does not render its rows yet: see its add_widgets warning)"),
    "IMAGE_WIDGET": "use WDS_IMAGE_WIDGET if your edition registers it",
    "ICON_WIDGET": "use WDS_ICON_BUTTON_WIDGET",
    "IFRAME_WIDGET": "use WDS_EMBED_WIDGET if your edition registers it, or WDS_CUSTOM_WIDGET",
    "CARD_WIDGET": "use WDS_CARD_WIDGET if your edition registers it",
    "SELECT_WIDGET": "use WDS_SELECT_WIDGET",
    "MULTI_SELECT_WIDGET_V2": "use WDS_MULTI_SELECT_WIDGET",
    "DATE_PICKER_WIDGET2": "use WDS_DATEPICKER_WIDGET",
    "CHART_WIDGET": "use WDS_CHART_WIDGET",
    "CUSTOM_WIDGET": "use WDS_CUSTOM_WIDGET",
}

# Widget types that belong to the responsive layout as they are.
ANVIL_LAYOUT_TYPES = frozenset({"SECTION_WIDGET", "ZONE_WIDGET"})


# Seen live on 2026-12-10 (Business edition): the List view compiles its row template from its
# children's *evaluated* props, where `{{currentItem...}}` has already failed, so no row gets
# its item; the first repeated row also crashes ("Something went wrong") in preview and in the
# deployed app. Added anyway (the caller asked for it), but never silently.
LIST_VIEW_WARNING = (
    "WDS_LIST_VIEW_WIDGET added, but on this Appsmith its rows did not work in live tests: "
    "currentItem bindings in the row template never resolve and the first row crashes. "
    "For a list of cards use one WDS_CARD_WIDGET per zone of a section (set_section_zones), or a custom widget that renders the cards."
)


def resolve_wds_type(widget_type: str) -> tuple[str, str | None]:
    """Return `(wds_type, warning_or_None)` for a widget requested on a responsive page.

    `WDS_*`, Anvil layout and UI module widget types pass through unchanged. A classic type
    with a known translation is translated, with a warning that says so. Any other classic
    type raises `ValueError`, with a suggestion when one is known."""
    wtype = (widget_type or "").strip()
    if not wtype:
        raise ValueError("widget_type is required")
    if wtype == "WDS_LIST_VIEW_WIDGET":
        return wtype, LIST_VIEW_WARNING
    if wtype.startswith("WDS_") or wtype in ANVIL_LAYOUT_TYPES or wtype.startswith("MODULE_WIDGET_"):
        return wtype, None
    if wtype in CLASSIC_TO_WDS:
        wds = CLASSIC_TO_WDS[wtype]
        return wds, (f"{wtype} is a fixed-layout type; added {wds}, its responsive equivalent. "
                     f"Pass {wds} directly to silence this warning.")
    if wtype in NO_WDS_EQUIVALENT:
        raise ValueError(f"{wtype} has no responsive equivalent: {NO_WDS_EQUIVALENT[wtype]}")
    raise ValueError(f"{wtype} is not a responsive widget type and has no known translation; "
                     "pick a WDS_* type (list_widget_types shows them)")
