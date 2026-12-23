import re

import cssbeautifier
import jsbeautifier
from bs4 import BeautifulSoup


def format_source(field: str, code: str) -> str:
    """Beautify a Custom Widget source field (`js`/`css`/`html`) so it reads cleanly in
    the widget's source editor. On any beautifier error the original code is returned
    untouched."""
    try:
        if field == "js":
            return jsbeautifier.beautify(code)
        if field == "css":
            return cssbeautifier.beautify(code)
        if field == "html":
            return BeautifulSoup(code, "html.parser").prettify()
    except Exception:
        return code
    return code


def pick(obj, allowed):
    """Return a new dict with only keys from `allowed`. Drops everything else."""
    if not isinstance(obj, dict):
        return obj
    return {k: obj[k] for k in allowed if k in obj}


def parse_function_names(body: str) -> list[str]:
    """The keys of `export default { ... }` whose values are functions: method shorthand, function
    expression or arrow. Not a full JS parser, but text inside strings, template literals, comments
    and regular expressions is never taken for code."""
    code = _mask_js(body)
    start = re.search(r"export\s+default\s*\{", code)
    if not start:
        return []
    names = []
    for begin, end in _object_entries(code, start.end()):
        entry = re.compile(r"\s*(?:async\b\s*(?!\s*[(:]))?\*?\s*([A-Za-z_$][\w$]*|\"[^\"]*\"|'[^']*')\s*([(:])").match(code, begin, end)
        if not entry:
            continue
        if entry.group(2) == "(" or _is_function(code[entry.end():end]):
            key = body[entry.start(1):entry.end(1)]
            names.append(key[1:-1] if key[0] in "\"'" else key)
    return names


def _is_function(value: str) -> bool:
    if re.match(r"\s*(?:async\b\s*)?(?:function\b|[A-Za-z_$][\w$]*\s*=>)", value):
        return True
    params = re.match(r"\s*(?:async\b\s*)?\(", value)
    if not params:
        return False
    depth = 1
    for i in range(params.end(), len(value)):
        depth += {"(": 1, ")": -1}.get(value[i], 0)
        if depth == 0:
            return bool(re.match(r"\s*=>", value[i + 1:]))
    return False


def _object_entries(code: str, start: int):
    """(start, end) of each top-level entry of the object literal whose `{` ends at `start`."""
    depth, begin = 0, start
    for i in range(start, len(code)):
        c = code[i]
        if c in "{[(":
            depth += 1
        elif c in "}])":
            if depth == 0:
                yield begin, i
                return
            depth -= 1
        elif c == "," and depth == 0:
            yield begin, i
            begin = i + 1


_REGEX_LITERAL = re.compile(r"/(?![*/])(?:\\.|\[(?:\\.|[^\]\\\n])*\]|[^/\\\[\n])+/[a-z]*")
# Where a `/` starts a regular expression instead of dividing: after an operator or a keyword.
_BEFORE_REGEX = re.compile(r"(?:^|[(,=:\[!&|?{};+\-*%~^<>]|\b(?:return|typeof|case|in|of|do|else|void|delete|await))\s*$")


def _mask_js(source: str) -> str:
    """`source` with the text of strings, template literals, comments and regular expressions
    blanked out, same length. Quotes stay, and so does the code inside `${ }`."""
    out = list(source)
    size = len(source)
    templates = []  # brace depth at which each open `${` closes
    depth = i = 0

    def blank(begin, end):
        for k in range(begin, min(end, size)):
            if out[k] != "\n":
                out[k] = " "

    def template_text(begin):
        """Blank template text from `begin`; returns where the code goes on."""
        k = begin
        while k < size and source[k] != "`" and not source.startswith("${", k):
            k += 2 if source[k] == "\\" else 1
        blank(begin, k)
        if source.startswith("${", k):
            templates.append(depth)
            return k + 1  # the `{` is counted by the loop, like any other
        return k + 1

    while i < size:
        c = source[i]
        if c in "\"'":
            end = i + 1
            while end < size and source[end] not in (c, "\n"):
                end += 2 if source[end] == "\\" else 1
            blank(i + 1, end)
            i = end + 1
        elif c == "`":
            i = template_text(i + 1)
        elif source.startswith("//", i):
            end = source.find("\n", i)
            end = size if end < 0 else end
            blank(i, end)
            i = end
        elif source.startswith("/*", i):
            end = source.find("*/", i + 2)
            end = size if end < 0 else end + 2
            blank(i, end)
            i = end
        elif c == "/" and _BEFORE_REGEX.search("".join(out[max(0, i - 40):i])) and (literal := _REGEX_LITERAL.match(source, i)):
            blank(i, literal.end())
            i = literal.end()
        else:
            if c == "{":
                depth += 1
            elif c == "}":
                depth -= 1
                if templates and templates[-1] == depth:
                    templates.pop()
                    i = template_text(i + 1)
                    continue
            i += 1
    return "".join(out)
