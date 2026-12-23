"""Refuse grid-only tools on responsive (Anvil) apps, with a hint to the right tool."""

GRID_HINTS: dict[str, str] = {
    "set_widget_bounds": "Use set_section_zones for column widths and reparent_widgets to move widgets.",
    "check_layout": "Use get_render_health.",
    "reset_widget_tree": "Delete and re-add the widgets instead.",
    "manage_tabs": ("Add a WDS_TABS_WIDGET with add_widgets (editions that register it) and set "
                    "its tabs with update_widgets."),
    "lint_design": "Not available for responsive pages yet.",
}

async def require_grid(tool: str, hint: str | None = None) -> None:
    """Raise `ValueError` when the current app uses the responsive (Anvil) layout. The hint
    defaults to the tool's entry in GRID_HINTS."""
    from appsmith_mcp import server  # lazy: server imports this module

    if await server._layout_system() == "ANVIL":
        raise ValueError(
            f"{tool} works on fixed-layout pages only; this app uses the responsive (Anvil) "
            f"layout. {GRID_HINTS[tool] if hint is None else hint}"
        )
