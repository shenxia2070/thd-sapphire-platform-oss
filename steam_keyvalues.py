"""Read the text KeyValues format used by Steam's local metadata."""

import re

TOKEN = re.compile(r'//[^\n]*|"((?:[^"\\]|\\.)*)"|([{}])|([^\s{}"]+)')


def read_keyvalues(path):
    text = path.read_text(encoding="utf-8-sig")
    root = {}
    parents = []
    node = root
    key = None
    for match in TOKEN.finditer(text):
        quoted, brace, bare = match.groups()
        if brace == "{":
            if key is None:
                raise ValueError("Invalid KeyValues block")
            child = {}
            node[key] = child
            parents.append(node)
            node, key = child, None
        elif brace == "}":
            if not parents or key is not None:
                raise ValueError("Invalid KeyValues delimiter")
            node = parents.pop()
        elif quoted is not None or bare is not None:
            token = re.sub(r'\\(["\\])', r'\1', quoted) if quoted is not None else bare
            if key is None:
                key = token
            else:
                node[key], key = token, None
    if parents or key is not None:
        raise ValueError("Incomplete KeyValues file")
    return root
