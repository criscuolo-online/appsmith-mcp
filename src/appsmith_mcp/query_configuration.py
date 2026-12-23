"""Safe preparation of Appsmith query and datasource configurations."""

from copy import deepcopy
from typing import Any, Mapping


SENSITIVE_HEADER_NAMES = frozenset(
    {"authorization", "proxy-authorization", "apikey", "x-api-key"}
)


REDACTED = "[REDACTED]"


def reject_redacted(value: Any) -> None:
    """Refuse a configuration copied from a read tool: writing the placeholder back would
    replace the stored secret."""
    if isinstance(value, Mapping):
        for child in value.values():
            reject_redacted(child)
    elif isinstance(value, list):
        for child in value:
            reject_redacted(child)
    elif isinstance(value, str) and REDACTED in value:
        raise ValueError(
            f"the configuration contains {REDACTED}, the placeholder the read tools show instead of a "
            "stored secret; nothing was written. Send only the keys to change: the others are kept as stored"
        )


def _join_path(parent: str, key: str) -> str:
    return f"{parent}.{key}" if parent else key


def _binding_paths(value: Any, path: str = "") -> list[dict[str, str]]:
    paths: list[dict[str, str]] = []
    if isinstance(value, Mapping):
        for key, child in value.items():
            paths.extend(_binding_paths(child, _join_path(path, str(key))))
    elif isinstance(value, list):
        for index, child in enumerate(value):
            paths.extend(_binding_paths(child, f"{path}[{index}]"))
    elif isinstance(value, str) and "{{" in value and "}}" in value:
        paths.append({"key": path})
    return paths


def _reject_literal_sensitive_headers(value: Any) -> None:
    if isinstance(value, Mapping):
        headers = value.get("headers")
        if isinstance(headers, list):
            for header in headers:
                if not isinstance(header, Mapping):
                    continue
                name = str(header.get("key") or "").strip().lower()
                header_value = header.get("value")
                if (
                    name in SENSITIVE_HEADER_NAMES
                    and isinstance(header_value, str)
                    and header_value.strip()
                    and not ("{{" in header_value and "}}" in header_value)
                ):
                    raise ValueError(
                        f"sensitive header '{name}' must use a binding; "
                        "a literal value is refused"
                    )
        for child in value.values():
            _reject_literal_sensitive_headers(child)
    elif isinstance(value, list):
        for child in value:
            _reject_literal_sensitive_headers(child)


def prepare_action_configuration(
    config: Mapping[str, Any],
) -> tuple[dict[str, Any], list[dict[str, str]]]:
    """Copy the configuration and return it with its binding paths."""
    prepared = deepcopy(dict(config))
    reject_redacted(prepared)
    _reject_literal_sensitive_headers(prepared)
    return prepared, _binding_paths(prepared)
