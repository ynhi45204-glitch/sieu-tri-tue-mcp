"""Liệt kê symbol (hàm/class) kèm số dòng: Python dùng ast, JS/TS/C# dùng tree-sitter."""
from __future__ import annotations

import ast
import importlib
from functools import lru_cache
from typing import Dict, List

# đuôi file -> (module grammar, hàm lấy language)
GRAMMARS = {
    ".js": ("tree_sitter_javascript", "language"),
    ".jsx": ("tree_sitter_javascript", "language"),
    ".mjs": ("tree_sitter_javascript", "language"),
    ".cjs": ("tree_sitter_javascript", "language"),
    ".ts": ("tree_sitter_typescript", "language_typescript"),
    ".mts": ("tree_sitter_typescript", "language_typescript"),
    ".cts": ("tree_sitter_typescript", "language_typescript"),
    ".tsx": ("tree_sitter_typescript", "language_tsx"),
    ".cs": ("tree_sitter_c_sharp", "language"),
}
SUPPORTED = (".py", *GRAMMARS)

# loại node -> loại symbol (tên lấy ở field "name")
NAMED = {
    "function_declaration": "function",
    "generator_function_declaration": "function",
    "local_function_statement": "function",
    "class_declaration": "class",
    "abstract_class_declaration": "class",
    "method_definition": "method",
    "abstract_method_signature": "method",
    "method_declaration": "method",
    "constructor_declaration": "constructor",
    "property_declaration": "property",
    "interface_declaration": "interface",
    "type_alias_declaration": "type",
    "enum_declaration": "enum",
    "struct_declaration": "struct",
    "record_declaration": "record",
    "delegate_declaration": "delegate",
    "internal_module": "namespace",
}
# node gán hàm vào tên: (field tên, field giá trị)
ASSIGNED = {
    "variable_declarator": ("name", "value"),
    "assignment_expression": ("left", "right"),
    "pair": ("key", "value"),
    "field_definition": ("property", "value"),
    "public_field_definition": ("name", "value"),
}
FUNCTION_VALUES = {"arrow_function", "function_expression", "generator_function", "class"}
WRAPPERS = {"lexical_declaration", "variable_declaration", "export_statement", "expression_statement"}


@lru_cache(maxsize=None)
def _parser(suffix: str):
    from tree_sitter import Language, Parser

    module, func = GRAMMARS[suffix]
    return Parser(Language(getattr(importlib.import_module(module), func)()))


def _item(name: str, kind: str, parent: str, start: int, end: int) -> Dict:
    return {"name": name, "qualified": f"{parent}.{name}" if parent else name,
            "kind": kind, "start": start, "end": end}


def _python(src: str) -> List[Dict]:
    out: List[Dict] = []
    stack = [(ast.parse(src), "")]
    while stack:
        node, parent = stack.pop()
        for child in ast.iter_child_nodes(node):
            inner = parent
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                kind = "class" if isinstance(child, ast.ClassDef) else "function"
                start = min([child.lineno] + [d.lineno for d in child.decorator_list])
                item = _item(child.name, kind, parent, start, child.end_lineno)
                out.append(item)
                inner = item["qualified"]
            stack.append((child, inner))
    return out


def _tree_sitter(src: str, suffix: str) -> List[Dict]:
    out: List[Dict] = []
    stack = [(_parser(suffix).parse(src.encode("utf-8")).root_node, "")]
    while stack:
        node, parent = stack.pop()
        name = kind = None
        span = node
        if node.type in NAMED:
            name, kind = node.child_by_field_name("name"), NAMED[node.type]
        elif node.type in ASSIGNED:
            name_field, value_field = ASSIGNED[node.type]
            value = node.child_by_field_name(value_field)
            if value is not None and value.type in FUNCTION_VALUES:
                name = node.child_by_field_name(name_field)
                kind = "class" if value.type == "class" else "function"
        inner = parent
        if name is not None:
            while span.parent is not None and span.parent.type in WRAPPERS:
                span = span.parent
            label = name.text.decode("utf-8", "replace").strip("'\"`")
            item = _item(label, kind, parent,
                         span.start_point[0] + 1, span.end_point[0] + 1)
            out.append(item)
            inner = item["qualified"]
        stack.extend((c, inner) for c in node.named_children)
    return out


def symbols(src: str, suffix: str) -> List[Dict]:
    """Trả symbol theo thứ tự dòng. Python lỗi cú pháp -> SyntaxError."""
    suffix = suffix.lower()
    src = src.lstrip("\ufeff")
    if suffix == ".py":
        found = _python(src)
    elif suffix in GRAMMARS:
        found = _tree_sitter(src, suffix)
    else:
        raise ValueError(f"Chưa hỗ trợ đuôi {suffix or '(none)'}. Hỗ trợ: {', '.join(SUPPORTED)}")
    return sorted(found, key=lambda s: (s["start"], -s["end"]))
