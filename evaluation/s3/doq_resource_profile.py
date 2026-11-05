"""Authored CoreDNS/quic-go interface interpretation with explicit assumptions.

This builds typed rule data, not Python callbacks executed by the explorer.
It does not claim to have lowered the missing S2 resource requirements.
"""
from copy import deepcopy


def field(var, name):
    return {"field": [var, name]}


def ident(var):
    return {"id": var}


def op(name, a, b):
    return {name: [a, b]}


def all_(*args):
    return {"all": list(args)}


def any_(*args):
    return {"any": list(args)}


def eq(a, b):
    return op("eq", a, b)


def count(typ, bind, where):
    return {"count": {"type": typ, "bind": bind, "where": where}}


def total(typ, bind, where, value):
    return {"sum": {"type": typ, "bind": bind, "where": where, "value": value}}


def integer(maximum, static=False):
    return {"kind": "int", "min": 0, "max": maximum, "static": static}


def enum(*values, static=False):
    return {"kind": "enum", "values": list(values), "static": static}


def make_resource_profile(case, evidence, *, version="1.14.2", streams=3,
                          connections=1, workers=1, scenario="stalled",
                          allow_idle=False):
    if version not in {"1.14.2", "1.14.3"}:
        raise ValueError("only the pinned primary comparison is supported")
    if (any(type(x) is not int for x in (streams, connections, workers))
            or not 1 <= connections <= streams <= 12 or not 1 <= workers <= 12):
        raise ValueError("finite domain requires 1 <= connections <= streams <= 12 and 1..12 workers")
    if scenario not in {"stalled", "normal", "mixed", "cleanup"}:
        raise ValueError("unknown scenario")
    if type(allow_idle) is not bool:
        raise ValueError("allow_idle must be Boolean")
    selected = next(v for v in case["versions"] if v["id"] == "core-" + version)
    if case["case_id"] != "doq-coredns-resource-lifecycle":
        raise ValueError("wrong case")
    core = "core-v" + version + "-server"
    qmap, qread, qstream = ("quic059-streams_map_incoming", "quic059-receive_stream", "quic059-stream")
    refs = [core, qmap, qread, qstream]
    sources = {s["id"]: s for s in evidence["sources"]}
    if sources[core]["revision"] != selected["revision"]:
        raise ValueError("case and implementation source revisions differ")
    if selected["dependencies"]["quic_go"] != "v0.59.0":
        raise ValueError("unsupported transport dependency")
    pins = {ref: {k: sources[ref][k] for k in ("revision", "sha256", "url")} for ref in refs}
    assumptions = {
        "finite_domain": "预建已连接对象和有限流身份；按序暴露流，不补回流信用。不是无限或完整 QUIC 模型。",
        "ordered_delivery": "只保留有序数据到达与代表性部分读取；隐藏包化、重传、帧排序和流控窗口。",
        "payload": "完整负载是长度 24 的有效不透明 DNS 请求；不生成或检验实际 DNS 字节。",
        "dispatch": "取得槽位和启动对应任务合为一步；真正读取另成一步。不同连接可以交错。",
        "cancellation": "关闭信号使对应连接的后续读取可返回错误；Go select 的槽位与取消同时就绪保留两种选择。",
        "service": "正常服务完成是有明确前提的抽象返回事件；无递归、发送成本或服务时间保证。",
        "reclamation": "任务返回释放 worker；任务对象与应用缓冲、传输对象、连接回收另成步骤。回收时序为模型假设，不是 Go GC 精确语义。",
        "retention": "在本有限范围内保守保留传输流至连接关闭；不据此估计真实内存上界或正常流回收速度。",
        "environment": "stalled 仅保留不完整前缀；normal 全部可完成；mixed 最后一个可完成；cleanup 允许连接关闭。没有发网络流量。",
        "progress": "无 idle 时有限最大路径隐含执行可用后续步骤；加入 idle 后不假定公平性。",
        "cost": "仅输出资源数量及逻辑负载字节，不是堆内存、RSS、CPU 或概率估计。",
    }
    types = {
        "Connection": {
            "closed": {"kind": "bool"}, "retained": {"kind": "bool"},
            "busy": {"kind": "bool"}, "opened": integer(streams),
            "cursor": integer(streams),
        },
        "Stream": {
            "connection": {"kind": "ref", "target": "Connection", "static": True},
            "ordinal": integer(streams, True), "delivery_cap": integer(26, True),
            "phase": enum("unused", "transport", "dispatch", "waiting",
                          "prefix", "body", "serving", "returned"),
            "task": enum("none", "waiter", "worker", "retired"),
            "transport": {"kind": "bool"}, "send_closed": {"kind": "bool"},
            "wire": integer(26), "read": integer(26),
            "prefix_buffer": integer(2), "body_buffer": integer(24),
            "outcome": enum("none", "completed", "aborted"),
        },
    }
    objects = {f"c{i}": {"type": "Connection", "fields": {
        "closed": False, "retained": True, "busy": False, "opened": 0, "cursor": 0}}
        for i in range(connections)}
    ordinals = [0] * connections
    for i in range(streams):
        c = i % connections
        objects[f"s{i}"] = {"type": "Stream", "fields": {
            "connection": f"c{c}", "ordinal": ordinals[c],
            "delivery_cap": 26 if scenario == "normal" or (scenario == "mixed" and i == streams - 1) else 1,
            "phase": "unused", "task": "none", "transport": False,
            "send_closed": False, "wire": 0, "read": 0,
            "prefix_buffer": 0, "body_buffer": 0, "outcome": "none",
        }}
        ordinals[c] += 1
    rules = []
    bind = {"s": "Stream", "c": "Connection"}
    related = eq(field("s", "connection"), ident("c"))
    phase = lambda value: eq(field("s", "phase"), value)
    task = lambda value: eq(field("s", "task"), value)
    open_ = eq(field("c", "closed"), False)
    closed = field("c", "closed")
    occupied = count("Stream", "w", eq(field("w", "task"), "worker"))
    room = op("lt", occupied, {"param": "workers"})
    full = op("ge", occupied, {"param": "workers"})
    def rule(name, guard, changes, refs=(), assumptions_=(), actor="implementation", bindings=None):
        actual_bind = bind if bindings is None else bindings
        rules.append({
            "id": name, "actor": actor, "bind": actual_bind,
            "guard": all_(related, guard) if actual_bind == bind else guard,
            "set": [{"target": list(k), "value": v} for k, v in changes],
            "evidence_refs": list(refs), "assumption_ids": list(assumptions_),
        })
    def changes(**kw):
        return [(("s", k), v) for k, v in kw.items()]
    rule("transport.open_in_order", all_(open_, phase("unused"),
         eq(field("s", "ordinal"), field("c", "opened"))),
         changes(phase="transport", transport=True, wire=1) +
         [(("c", "opened"), op("add", field("c", "opened"), 1))],
         [qmap], ["finite_domain", "ordered_delivery", "environment"], "environment")
    rule("transport.deliver_prefix", all_(open_, field("s", "transport"),
         eq(field("s", "wire"), 1), op("ge", field("s", "delivery_cap"), 2)),
         changes(wire=2), [qread], ["ordered_delivery", "payload"], "environment")
    rule("transport.deliver_partial_body", all_(open_, field("s", "transport"),
         eq(field("s", "wire"), 2), op("ge", field("s", "delivery_cap"), 3)),
         changes(wire=3), [qread], ["ordered_delivery", "payload"], "environment")
    rule("transport.deliver_body", all_(open_, field("s", "transport"),
         any_(eq(field("s", "wire"), 2), eq(field("s", "wire"), 3)),
         eq(field("s", "delivery_cap"), 26)),
         changes(wire=26), [qread], ["ordered_delivery", "payload"], "environment")
    rule("core.accept", all_(open_, phase("transport"), eq(field("c", "busy"), False),
         eq(field("s", "ordinal"), field("c", "cursor"))),
         changes(phase="dispatch") + [(("c", "busy"), True),
         (("c", "cursor"), op("add", field("c", "cursor"), 1))], [core, qmap], ["finite_domain"])
    rule("core.acquire_and_spawn", all_(phase("dispatch"), room),
         changes(phase="prefix", task="worker") + [(("c", "busy"), False)],
         [core], ["dispatch", "cancellation"])
    if version == "1.14.2":
        rule("core.spawn_waiter", all_(phase("dispatch"), full),
             changes(phase="waiting", task="waiter") + [(("c", "busy"), False)], [core], ["dispatch"])
        rule("core.waiter_acquire", all_(phase("waiting"), room),
             changes(phase="prefix", task="worker"), [core], ["dispatch", "cancellation"])
        rule("core.cancel_waiter", all_(phase("waiting"), closed),
             changes(phase="returned", task="retired", send_closed=True, outcome="aborted"),
             [core, qstream], ["cancellation", "reclamation"])
    else:
        rule("core.cancel_dispatch", all_(phase("dispatch"), closed),
             changes(phase="returned", send_closed=True, outcome="aborted") + [(("c", "busy"), False)],
             [core, qstream], ["cancellation"])
    rule("core.allocate_prefix", all_(task("worker"), phase("prefix"),
         eq(field("s", "prefix_buffer"), 0)),
         changes(prefix_buffer=2), [core], ["reclamation"])
    rule("core.read_partial_prefix", all_(open_, task("worker"), phase("prefix"),
         eq(field("s", "prefix_buffer"), 2), eq(field("s", "read"), 0),
         op("ge", field("s", "wire"), 1)),
         changes(read=1), [core, qread], ["ordered_delivery"])
    rule("core.read_prefix_allocate_body", all_(open_, task("worker"), phase("prefix"),
         eq(field("s", "prefix_buffer"), 2), op("ge", field("s", "wire"), 2)),
         changes(read=2, phase="body", body_buffer=24), [core, qread], ["payload", "reclamation"])
    rule("core.read_partial_body", all_(open_, task("worker"), phase("body"),
         eq(field("s", "read"), 2), op("ge", field("s", "wire"), 3)),
         changes(read=3), [core, qread], ["ordered_delivery"])
    rule("core.read_complete", all_(open_, task("worker"), phase("body"),
         eq(field("s", "wire"), 26)),
         changes(read=26, phase="serving"), [core, qread], ["payload"])
    rule("core.service_return", all_(open_, task("worker"), phase("serving")),
         changes(phase="returned", task="retired", outcome="completed"),
         [core], ["service", "reclamation"])
    rule("core.error_return", all_(closed, task("worker")),
         changes(phase="returned", task="retired", outcome="aborted"),
         [core, qread, qstream], ["cancellation", "reclamation"])
    rule("runtime.reclaim_application", all_(phase("returned"), task("retired")),
         changes(task="none", prefix_buffer=0, body_buffer=0),
         [], ["reclamation"], "runtime")
    rule("transport.reclaim_stream", all_(closed, field("s", "transport"), task("none"),
         any_(phase("transport"), phase("returned"))),
         changes(transport=False, phase="returned", wire=0, read=0),
         [qmap], ["reclamation", "retention"], "runtime")
    if scenario == "cleanup":
        rule("environment.close_connection", eq(field("c", "closed"), False),
             [(("c", "closed"), True)], [qmap, qstream],
             ["environment", "cancellation"], "environment", {"c": "Connection"})
    attached = count("Stream", "q", all_(eq(field("q", "connection"), ident("c")),
                                                       field("q", "transport")))
    rule("runtime.reclaim_connection", all_(closed, field("c", "retained"),
         eq(field("c", "busy"), False), eq(attached, 0)),
         [(("c", "retained"), False)], [], ["reclamation"], "runtime", {"c": "Connection"})
    if allow_idle:
        rules.append({"id": "environment.idle", "actor": "environment", "bind": {},
                      "guard": True, "set": [], "stutter": True,
                      "evidence_refs": [], "assumption_ids": ["progress"]})
    count_s = lambda condition: count("Stream", "q", condition)
    metrics = {
        "workers": occupied,
        "waiter_tasks": count_s(eq(field("q", "task"), "waiter")),
        "allocated_tasks": count_s(op("ne", field("q", "task"), "none")),
        "transport_streams": count_s(field("q", "transport")),
        "unaccepted_streams": count_s(phase_q := eq(field("q", "phase"), "transport")),
        "dispatch_waits": count_s(eq(field("q", "phase"), "dispatch")),
        "retained_connections": count("Connection", "q", field("q", "retained")),
        "application_buffer_bytes": total("Stream", "q", True,
            op("add", field("q", "prefix_buffer"), field("q", "body_buffer"))),
        "unconsumed_payload_bytes": total("Stream", "q", True,
            op("sub", field("q", "wire"), field("q", "read"))),
        "completed_handlers": count_s(eq(field("q", "outcome"), "completed")),
    }
    invariant_expressions = {
        "worker_capacity": op("le", occupied, {"param": "workers"}),
        "read_within_delivery": eq(count_s(op("gt", field("q", "read"), field("q", "wire"))), 0),
        "single_dispatch_per_connection": eq(count("Connection", "c", op("gt",
            count("Stream", "q", all_(eq(field("q", "connection"), ident("c")),
                                      eq(field("q", "phase"), "dispatch"))), 1)), 0),
        "retained_stream_for_task": eq(count_s(all_(
            op("ne", field("q", "task"), "none"), eq(field("q", "transport"), False))), 0),
    }
    cleanup = []
    for c in range(connections):
        identity = {"object": f"c{c}"}
        trigger = op("gt", count("Connection", "q", all_(eq(ident("q"), identity),
                                                          field("q", "closed"))), 0)
        released = eq(count("Connection", "q", all_(eq(ident("q"), identity),
                                                     field("q", "retained"))), 0)
        cleanup.append({"id": f"cleanup-c{c}", "trigger": trigger, "fulfilled": released,
                        "source": {"kind": "conditional_model_obligation",
                                   "evidence_refs": [core, qmap, qread],
                                   "assumption_ids": ["reclamation", "progress", "cancellation"]}})
    targets = {
        "waiter_backlog": op("gt", metrics["waiter_tasks"], 0),
        "partial_read_holds_worker": op("gt", count_s(all_(
            eq(field("q", "task"), "worker"), eq(field("q", "read"), 1))), 0),
        "completed_handler": op("gt", metrics["completed_handlers"], 0),
        "all_handlers_completed": eq(metrics["completed_handlers"], streams),
        "transport_backlog_without_waiter": all_(op("gt", metrics["unaccepted_streams"], 0),
                                                 eq(metrics["waiter_tasks"], 0)),
        "all_resources_released": all_(eq(metrics["retained_connections"], 0),
                                       eq(metrics["transport_streams"], 0),
                                       eq(metrics["allocated_tasks"], 0)),
    }
    return {
        "representation": "finite_resource_contracts", "schema_version": 1,
        "id": f"doq-resources-{version}-{scenario}", "case_id": case["case_id"],
        "version": deepcopy(selected), "readiness_scope": "authored_external_contracts_only",
        "source_s2_coverage": {"status": "not_lowered", "blocker": "UQ-5",
                               "note": "原 S2 要求仍需映射；本模型不宣称来自自动规范组合。"},
        "parameters": {"workers": workers},
        "parameter_types": {"workers": integer(12)},
        "scenario": {"streams": streams, "connections": connections, "workers": workers,
                     "name": scenario, "allow_idle": allow_idle},
        "types": types, "objects": objects, "rules": rules,
        "evidence_pins": pins, "assumptions": assumptions,
        "metrics": metrics, "targets": targets,
        "invariants": [{"id": k, "expression": v} for k, v in invariant_expressions.items()],
        "cleanup_obligations": cleanup,
        "boundary": "有限外部契约解释；无时钟、无概率、无真实内存成本、无流信用补回；不是完整 RFC 或 CVE 复现。",
    }
