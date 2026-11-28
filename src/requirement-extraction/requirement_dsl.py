"""Experimental, reversible S2 surface syntax; no execution or model calls.

Version 1 retains the current AST and evidence paths. Concepts remain lexical
labels; bind is not quantification. Equality is syntax for call equal(left,
right), not assignment. Normative words retain their original BCP 14 spelling.
"""

from copy import deepcopy
import json
import re

from structured_requirement import OPERATOR_ARGUMENTS, validate_requirement


MODALITIES = frozenset({"MUST", "MUST_NOT", "REQUIRED", "SHALL", "SHALL_NOT",
                        "SHOULD", "SHOULD_NOT", "RECOMMENDED", "NOT_RECOMMENDED",
                        "MAY", "OPTIONAL"})
RESERVED = MODALITIES | set(OPERATOR_ARGUMENTS) | {
    "requirement", "dsl", "bind", "context", "scope", "forall", "exists",
    "where", "opaque", "true", "false",
}
_IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")
_TOKEN = re.compile(
    r'(?P<space>\s+)|(?P<escaped>@"(?:[^"\\\x00-\x1f]|\\.)*")'
    r'|(?P<string>"(?:[^"\\\x00-\x1f]|\\.)*")'
    r'|(?P<number>-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?)'
    r'|(?P<name>[A-Za-z_][A-Za-z0-9_]*)|(?P<symbol>==|[{}()\[\],;:.=])'
)


def _json(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False)


def _name(value):
    return value if _IDENTIFIER.fullmatch(value) and value not in RESERVED else "@" + _json(value)


def _op(name, **args):
    return {"kind": "op", "name": name, "args": args}


def render_unit(unit):
    """Render ID, requirement and modality only; metadata is kept separately."""
    validate_requirement(unit["requirement"])
    modality = unit["provenance"]["normative_keyword"]
    if modality not in MODALITIES:
        raise ValueError("unsupported normative keyword")
    if not isinstance(unit["semantic_unit_id"], str) or not unit["semantic_unit_id"].strip():
        raise ValueError("expected nonempty unit ID")

    def block(node, depth):
        pad = "  " * (depth + 1)
        lines = ["{"]
        if node["kind"] == "scope":
            bindings = ", ".join(f"{_name(k)}: {_json(v)}" for k, v in node["bindings"].items())
            lines.append(pad + "bind " + bindings + ";")
            if node["context"]:
                lines.append(pad + "context {")
                lines.extend(pad + "  " + expr(n, depth + 2) + ";" for n in node["context"])
                lines.append(pad + "}")
            node = node["body"]
        lines.append(pad + expr(node, depth + 1) + ";")
        lines.append("  " * depth + "}")
        return "\n".join(lines)

    def argument(value, depth):
        if isinstance(value, list):
            return "[" + ", ".join(expr(n, depth) for n in value) + "]"
        return expr(value, depth)

    def expr(node, depth):
        kind = node["kind"]
        if kind == "ref":
            return _name(node["name"])
        if kind == "value":
            return _json(node["value"])
        if kind == "field":
            owner = expr(node["owner"], depth)
            if node["owner"]["kind"] not in {"ref", "field", "call"}:
                owner = "(" + owner + ")"
            return owner + "." + _name(node["name"])
        if kind == "opaque":
            return "opaque(" + _json(node["text"]) + ")"
        if kind == "scope":
            return "scope " + block(node, depth)
        if kind == "quantify":
            variable = node["variable"]
            head = f'{node["quantifier"]} {_name(variable["name"])}: {_json(variable["concept"])}'
            if node["restriction"] is not None:
                head += " where " + expr(node["restriction"], depth)
            return head + " " + block(node["body"], depth)
        name, args = node["name"], node["args"]
        if kind == "call":
            if name == "equal" and list(args) == ["left", "right"] and all(
                    isinstance(v, dict) for v in args.values()):
                return "(" + expr(args["left"], depth) + " == " + expr(args["right"], depth) + ")"
            return _name(name) + "(" + ", ".join(
                _name(k) + "=" + argument(v, depth) for k, v in args.items()) + ")"
        if name == "norm":
            return modality + " " + expr(args["body"], depth)
        if name == "when":
            return "when " + expr(args["condition"], depth) + " " + block(args["body"], depth)
        if name in {"all", "any", "sequence"}:
            pad = "  " * (depth + 1)
            return name + " {\n" + "\n".join(
                pad + expr(n, depth + 1) + ";" for n in args["items"]) + "\n" + "  " * depth + "}"
        if name == "not":
            return "not (" + expr(args["body"], depth) + ")"
        return name + "(" + ", ".join(
            _name(k) + "=" + expr(v, depth) for k, v in args.items()) + ")"

    return "dsl 1;\nrequirement " + _json(unit["semantic_unit_id"]) + " " + block(unit["requirement"], 0) + "\n"


class _Parser:
    def __init__(self, text):
        self.tokens = []
        position = 0
        while position < len(text):
            match = _TOKEN.match(text, position)
            if match is None:
                raise ValueError(f"invalid DSL token at character {position}")
            if match.lastgroup != "space":
                self.tokens.append((match.lastgroup, match.group(), position))
            position = match.end()
        self.tokens.append(("eof", "", len(text)))
        self.index = 0
        self.modalities = []

    def peek(self, value):
        return self.tokens[self.index][1] == value

    def take(self, expected=None):
        kind, value, position = self.tokens[self.index]
        if kind == "eof" or (expected is not None and value != expected):
            raise ValueError(f"expected {expected or 'expression'} at character {position}")
        self.index += 1
        return kind, value

    def name(self):
        kind, value = self.take()
        if kind == "escaped":
            return json.loads(value[1:])
        if kind != "name" or value in RESERVED:
            raise ValueError("expected identifier; use @ followed by a JSON string for reserved names")
        return value

    def string(self):
        kind, value = self.take()
        if kind != "string":
            raise ValueError("expected JSON string")
        return json.loads(value)

    def block(self):
        self.take("{")
        bindings, context = None, []
        if self.peek("bind"):
            self.take()
            bindings = {}
            while True:
                name = self.name()
                self.take(":")
                if name in bindings:
                    raise ValueError("duplicate binding")
                bindings[name] = self.string()
                if not self.peek(","):
                    break
                self.take()
            self.take(";")
            if self.peek("context"):
                self.take()
                context = self.items()
        body = self.expr()
        self.take(";")
        self.take("}")
        return ({"kind": "scope", "bindings": bindings, "context": context, "body": body}
                if bindings is not None else body)

    def items(self):
        self.take("{")
        items = []
        while not self.peek("}"):
            items.append(self.expr())
            self.take(";")
        self.take("}")
        return items

    def arguments(self):
        self.take("(")
        args = {}
        if not self.peek(")"):
            while True:
                key = self.name()
                self.take("=")
                if key in args:
                    raise ValueError("duplicate argument")
                if self.peek("["):
                    self.take()
                    value = []
                    if not self.peek("]"):
                        while True:
                            value.append(self.expr())
                            if not self.peek(","):
                                break
                            self.take()
                    self.take("]")
                else:
                    value = self.expr()
                args[key] = value
                if not self.peek(","):
                    break
                self.take()
        self.take(")")
        return args

    def expr(self):
        node = self.primary()
        while self.peek("."):
            self.take()
            node = {"kind": "field", "owner": node, "name": self.name()}
        if self.peek("=="):
            self.take()
            right = self.primary()
            while self.peek("."):
                self.take()
                right = {"kind": "field", "owner": right, "name": self.name()}
            node = {"kind": "call", "name": "equal", "args": {"left": node, "right": right}}
        return node

    def primary(self):
        kind, value, _ = self.tokens[self.index]
        if value in MODALITIES:
            self.take()
            self.modalities.append(value)
            return _op("norm", body=self.expr())
        if value == "when":
            self.take()
            condition = self.expr()
            return _op("when", condition=condition, body=self.block())
        if value in {"forall", "exists"}:
            self.take()
            name = self.name()
            self.take(":")
            concept, restriction = self.string(), None
            if self.peek("where"):
                self.take()
                restriction = self.expr()
            return {"kind": "quantify", "quantifier": value,
                    "variable": {"name": name, "concept": concept},
                    "restriction": restriction, "body": self.block()}
        if value == "scope":
            self.take()
            node = self.block()
            if node["kind"] != "scope":
                raise ValueError("scope requires bind")
            return node
        if value in {"all", "any", "sequence"}:
            self.take()
            return _op(value, items=self.items())
        if value == "not":
            self.take()
            self.take("(")
            body = self.expr()
            self.take(")")
            return _op("not", body=body)
        if value in {"requires", "before", "only_after"}:
            self.take()
            return {"kind": "op", "name": value, "args": self.arguments()}
        if value == "opaque":
            self.take()
            self.take("(")
            text = self.string()
            self.take(")")
            return {"kind": "opaque", "text": text}
        if value == "(":
            self.take()
            node = self.expr()
            self.take(")")
            return node
        if kind in {"string", "number"} or value in {"true", "false"}:
            self.take()
            return {"kind": "value", "value": json.loads(value)}
        name = self.name()
        if self.peek("("):
            return {"kind": "call", "name": name, "args": self.arguments()}
        return {"kind": "ref", "name": name}


def parse_requirement(text):
    """Parse the body, check bindings/operators and require exactly one modality."""
    parser = _Parser(text)
    parser.take("dsl")
    parser.take("1")
    parser.take(";")
    parser.take("requirement")
    identifier = parser.string()
    requirement = parser.block()
    if parser.tokens[parser.index][0] != "eof":
        raise ValueError("trailing DSL content")
    if not identifier.strip() or len(parser.modalities) != 1:
        raise ValueError("expected unit ID and exactly one normative keyword")
    validate_requirement(requirement)
    return {"semantic_unit_id": identifier, "requirement": requirement,
            "normative_keyword": parser.modalities[0]}


def unit_metadata(unit):
    """Keep evidence/issues and source metadata without a second semantic body."""
    result = deepcopy(unit)
    del result["requirement"]
    del result["provenance"]["normative_keyword"]
    return result


def restore_unit(text, metadata):
    """Restore a unit; callers must revalidate citations and acceptance if edited."""
    parsed = parse_requirement(text)
    if parsed["semantic_unit_id"] != metadata["semantic_unit_id"]:
        raise ValueError("DSL and metadata unit IDs differ")
    if "requirement" in metadata or "normative_keyword" in metadata["provenance"]:
        raise ValueError("metadata must not duplicate the DSL semantic body")
    result = deepcopy(metadata)
    result["requirement"] = parsed["requirement"]
    result["provenance"]["normative_keyword"] = parsed["normative_keyword"]
    return result
