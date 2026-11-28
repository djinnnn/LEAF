"""从已接收的 S2 单元中定位变量指代和候选模型映射位置。"""


def _child(path, key):
    return path + "/" + str(key).replace("~", "~0").replace("/", "~1")


def index_unit_structure(entry: dict, norm_bindings: list[dict], *, with_scopes=False) -> dict:
    """原样保留 entry 和本单元的 norm_bindings。所有新增路径均相对于 unit。

    declarations 以声明路径为键，references 列出引用该声明的 ref 路径。
    candidates 只定位表达式，不解释其模型含义。
    """
    declarations = {}
    candidates = []
    scopes = {}

    def declare(environment, path, name, concept):
        declarations[path] = {"name": name, "concept": concept, "references": []}
        environment[name] = path

    def visit(node, path, environment):
        kind = node["kind"]
        if kind in ("call", "field", "value", "opaque"):
            candidates.append({"path": path, "kind": kind})
        if with_scopes:
            scopes[path] = environment

        if kind == "scope":
            local = environment.copy()
            for name, concept in node["bindings"].items():
                declare(local, _child(path + "/bindings", name), name, concept)
            if with_scopes:
                scopes[path] = local
            for i, fact in enumerate(node["context"]):
                visit(fact, _child(path + "/context", i), local)
            visit(node["body"], path + "/body", local)
        elif kind == "quantify":
            local = environment.copy()
            variable = node["variable"]
            declare(local, path + "/variable", variable["name"], variable["concept"])
            if with_scopes:
                scopes[path] = local
            if node["restriction"] is not None:
                visit(node["restriction"], path + "/restriction", local)
            visit(node["body"], path + "/body", local)
        elif kind == "ref":
            name = node["name"]
            if name not in environment:
                raise ValueError(f"{path}: unbound reference {name!r}")
            declarations[environment[name]]["references"].append(path)
        elif kind == "field":
            visit(node["owner"], path + "/owner", environment)
        elif kind in ("call", "op"):
            for argument, value in node["args"].items():
                arg_path = _child(path + "/args", argument)
                if isinstance(value, list):
                    for i, item in enumerate(value):
                        visit(item, _child(arg_path, i), environment)
                else:
                    visit(value, arg_path, environment)
        elif kind not in ("value", "opaque"):
            raise ValueError(f"{path}: unknown S2 node kind {kind!r}")

    visit(entry["unit"]["requirement"], "/requirement", {})
    return {**entry, **({"scopes": scopes} if with_scopes else {}),
            "declarations": declarations, "candidates": candidates,
            "norm_bindings": [b for b in norm_bindings if b["unit_pointer"] == entry["unit_pointer"]]}
