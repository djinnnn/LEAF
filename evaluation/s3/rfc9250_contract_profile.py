"""Auditable finite interpretation of two RFC9250 requirements, optionally three.

This is authored semantic input, not an automatically learned protocol model.
The generic lowerer consumes these contracts; it has no RFC-specific branches.
"""
QUEUE = "RFC9250:section-4.5-3:A4:U1"
FAILURE = "RFC9250:section-4.4-6:A2:U1"
MESSAGE_ID = "RFC9250:section-4.2.1-1:A1:U1"
PORT = "RFC9250:section-4.1.1-2:A1:U1"
CANCEL = "RFC9250:section-4.3.1-5:A2:U1"
REGISTRATION = "RFC9250:section-8.4-5:A1:U1"
PIN = "252ec3a74187e4dbbdcd997ec19fde3d421f5e814bec7d4aa91877f0e36744c4"


def arg(name):
    return {"arg": name}


def field(owner, name):
    return {"field": [owner, name]}


def fact(name, *args):
    return {"fact": [name, *args]}


def not_(expression):
    return {"not": expression}


def all_(*expressions):
    return {"all": list(expressions)}


def make_profile(packet, scenario="queue_then_failure", *, include_message_id=False):
    if packet["source_s2_sha256"] != PIN:
        raise ValueError("built-in interpretation requires its reviewed S2 snapshot")
    if scenario not in {"queue_then_failure", "early_failure", "idle"}:
        raise ValueError("unknown finite scenario")
    units = {u["semantic_unit_id"]: u for u in packet["units"]}
    if not {QUEUE, FAILURE} <= units.keys():
        raise ValueError("built-in profile requires both queue and failure source units")
    def evidence(uid):
        return [{"source_id": e["source_id"], "quote": e["quote"]}
                for e in units[uid]["evidence"]]
    definitions = []
    def predicate(name, signature, expression, uid=QUEUE, fixed=None):
        definitions.append({"id": "doq." + name, "source_call": name, "kind": "predicate",
                            "signature": signature, "expression": expression,
                            "fixed_arguments": fixed or {}, "evidence": evidence(uid),
                            "assumption_ids": ["observations", "objects"]})
    def operation(name, signature, guard, add, delete, uid=QUEUE, fixed=None):
        definitions.append({"id": "doq." + name, "source_call": name, "kind": "operation",
                            "signature": signature, "guard": guard, "add": add, "delete": delete,
                            "fixed_arguments": fixed or {}, "evidence": evidence(uid),
                            "assumption_ids": ["operations", "scheduling"]})
    t, s, c = arg("transaction"), arg("agent"), arg("connection")
    connection = field(t, "connection")
    active = fact("active", t)
    available = all_(active, not_(fact("failed", connection)), not_(fact("closed", connection)))
    predicate("transaction_connection", {"transaction": "Transaction", "connection": "Connection"},
              {"eq": [connection, c]})
    predicate("on_connection", {"transaction": "Transaction", "connection": "Connection"},
              {"eq": [connection, c]}, FAILURE)
    predicate("supports", {"agent": "Server", "feature": "String"}, True,
              fixed={"feature": "0-RTT"})
    predicate("received_in", {"agent": "Server", "transaction": "Transaction",
                             "data": "String", "connection": "Connection"},
              fact("received", s, t, c), fixed={"data": "0-RTT data"})
    predicate("equal", {"left": "Scalar", "right": "Scalar"},
              {"eq": [arg("left"), arg("right")]})
    predicate("reports_handshake_complete", {"agent": "Server", "connection": "Connection"},
              fact("handshake", s, c))
    predicate("fails", {"connection": "Connection"}, fact("failed", c), FAILURE)
    predicate("in_progress", {"transaction": "Transaction"}, active, FAILURE)
    operation("queue", {"agent": "Server", "transaction": "Transaction"}, available,
              [["queued", t]], [])
    operation("process", {"agent": "Server", "transaction": "Transaction"},
              all_(available, fact("queued", t)), [["processed", t]], [["queued", t], ["active", t]])
    operation("reply", {"agent": "Server", "transaction": "Transaction",
                       "response_code": "String", "extended_dns_error": "String",
                       "rcode_mechanism": "String", "error_mechanism": "String"},
              available, [["replied", t]], [["active", t]],
              fixed={"response_code": "REFUSED", "extended_dns_error": "Too Early",
                     "rcode_mechanism": "RFC6891 extended RCODE",
                     "error_mechanism": "RFC8914 extended DNS errors"})
    operation("close", {"agent": "Server", "connection": "Connection", "error_code": "String"},
              all_(not_(fact("failed", c)), not_(fact("closed", c))),
              [["closed", c]], [], fixed={"error_code": "DOQ_PROTOCOL_ERROR"})
    operation("abandon", {"transaction": "Transaction"}, active,
              [["abandoned", t]], [["active", t], ["queued", t]], FAILURE)
    # only_after contributes a prohibition on timing, not permission to process.
    # The optional processing capability is an explicit model interpretation.
    next(d for d in definitions if d["source_call"] == "process")["constraint_capability"] = True
    fail_guard = all_(not_(fact("failed", "c0")), fact("queued", "t0"))
    if scenario == "early_failure":
        fail_guard = all_(not_(fact("failed", "c0")), fact("received", "server0", "t0", "c0"))
    profile = {
        "id": "rfc9250.queue-failure.v1." + scenario, "source_s2_sha256": PIN,
        "unit_ids": [QUEUE, FAILURE], "activation_policy": "once_per_ground_requirement",
        "model_role": "normative",
        "requirement_semantics": [
            {"unit_id": QUEUE, "path": "/requirement/body/args/body", "status": "resolved",
             "kind": "trace", "window": "eventually_after_activation", "assumption_ids": ["scheduling"]},
            {"unit_id": FAILURE, "path": "/requirement/body/args/body/body", "status": "resolved",
             "kind": "trace", "window": "eventually_after_activation", "assumption_ids": ["scheduling"]}],
        "types": ["Server", "Connection", "Transaction"],
        "concepts": {"server": "Server", "QUIC connection": "Connection",
                     "connection": "Connection", "transaction": "Transaction"},
        "objects": {
            "server0": {"type": "Server", "fields": {"TLS stack": "server0"}},
            "server1": {"type": "Server", "fields": {"TLS stack": "server1"}},
            "c0": {"type": "Connection", "fields": {}},
            "c1": {"type": "Connection", "fields": {}},
            "t0": {"type": "Transaction", "fields": {"connection": "c0", "OPCODE": "UPDATE"}},
            "t1": {"type": "Transaction", "fields": {"connection": "c0", "OPCODE": "UPDATE"}},
            "t2": {"type": "Transaction", "fields": {"connection": "c1", "OPCODE": "UPDATE"}},
        },
        "facts": {"active": ["Transaction"], "queued": ["Transaction"],
                  "processed": ["Transaction"], "replied": ["Transaction"],
                  "abandoned": ["Transaction"], "closed": ["Connection"], "failed": ["Connection"],
                  "handshake": ["Server", "Connection"],
                  "received": ["Server", "Transaction", "Connection"]},
        "history_facts": ["handshake", "received", "failed"],
        "initial_facts": [["active", name] for name in ("t0", "t1", "t2")],
        "events": [
            {"id": "early-data-0", "guard": not_(fact("failed", "c0")),
             "add": [["received", "server0", "t0", "c0"]], "delete": []},
            {"id": "local-tls-complete-0", "guard": True,
             "add": [["handshake", "server0", "c0"]], "delete": []},
            {"id": "peer-tls-complete-0", "guard": True,
             "add": [["handshake", "server1", "c0"]], "delete": []},
            {"id": "failure-0", "guard": fail_guard, "add": [["failed", "c0"]], "delete": []},
        ],
        "definitions": definitions, "allow_idle": scenario == "idle",
        "assumptions": {
            "objects": "Finite scenario: two endpoints, two connections and three transactions. "
                       "t0/t1 share c0; t2 belongs to c1. These are scenario identities, not RFC facts.",
            "observations": "One occurrence per listed observation; received data and endpoint-local "
                            "TLS/failure observations persist as history facts. All selected transactions "
                            "are UPDATE and initially in progress. Source fields are static in this scenario.",
            "operations": "Abstract operation completion is atomic. Queue retains in-progress status; "
                          "process/reply/abandon terminate it. Abandon removes queued work. Close does not "
                          "imply failure. These effect contracts are model interpretations, not deductions "
                          "from the selected call names. Optional processing is a contract capability "
                          "available only after the queue branch witness, not an eventual duty derived "
                          "from only_after. No unselected sibling norm is claimed as covered.",
            "scheduling": "One activation per grounded norm. Any retains alternatives until a positive "
                          "branch is satisfied. No arbitrary idle unless selected. Thus finite maximal "
                          "executions impose a progress assumption; no unbounded fairness claim.",
            "scenario": ("Failure may occur after receipt but before the handling choice."
                         if scenario == "early_failure" else
                         "Failure is restricted to the queue branch while t0 is still queued; "
                         "this is a scenario restriction, not a protocol guarantee."),
        },
    }
    profile["scope_notes"] = {
        PORT: {"disposition": "deferred", "reason": "Connection establishment is a prerequisite; "
               "nested action descriptions, mutual agreement over party lists and port domains need contracts.",
               "needed": ["action-valued terms", "party lists", "UDP port domain", "establish_connection"]},
        CANCEL: {"disposition": "deferred", "reason": "Cancellation belongs in the runtime target, but "
                 "RESET/FIN occurrence order, completion exceptions and the purpose argument remain unresolved. "
                 "The neighboring MUST NOT continue processing is not the selected SU's positive norm.",
                 "needed": ["before occurrence semantics", "RESET/FIN observations", "purpose terms", "issue_RESET_STREAM"]},
        REGISTRATION: {"disposition": "excluded", "reason": "This requirement constrains IANA registration "
                       "metadata. The current runtime query/transaction model contains no registration operations.",
                       "needed": ["Separate metadata-validation scope if registration compliance is required"]},
        MESSAGE_ID: {"disposition": "deferred", "reason": "Query preparation requires a writable field "
                     "identity and an explicit boundary between preparation and transmission.",
                     "needed": ["DNS query domain", "writable Message ID location", "sending and set contracts"]},
    }
    if include_message_id:
        add_message_id(profile, units)
    return profile


def add_message_id(profile, units):
    """Extend the existing interpretation using the actual third reviewed SU."""
    if MESSAGE_ID not in units:
        raise ValueError("message-id extension requires its reviewed source unit")
    evidence = [{"source_id": e["source_id"], "quote": e["quote"]} for e in units[MESSAGE_ID]["evidence"]]
    profile["id"] += ".message-id"
    profile["unit_ids"].append(MESSAGE_ID)
    profile["requirement_semantics"].append({
        "unit_id": MESSAGE_ID, "path": "/requirement/body/args/body", "status": "resolved",
        "kind": "step", "phase": "before", "event": "send_query",
        "anchor": "/requirement/body/args/condition", "assumption_ids": ["message_id"]})
    profile["scope_notes"][MESSAGE_ID]["disposition"] = "selected"
    profile["scope_notes"][MESSAGE_ID]["reason"] = "Included through explicit query-preparation and writable-field contracts."
    profile["scope_notes"][MESSAGE_ID]["needed"] = []
    profile["types"] += ["Query", "MessageIdField"]
    profile["concepts"]["DNS query"] = "Query"
    profile["field_locations"] = []
    for q, connection in (("q0", "c0"), ("q1", "c1")):
        location = q + ".message-id"
        profile["objects"][q] = {"type": "Query", "fields": {"connection": connection}}
        profile["objects"][location] = {"type": "MessageIdField", "fields": {"owner": q}}
        profile["field_locations"].append({"owner": q, "field": "DNS Message ID", "location": location})
        profile["initial_facts"].append(["message_id", location, 7])
    profile["facts"].update({"preparing_query": ["Query", "Connection"],
                             "sent_query": ["Query", "Connection"],
                             "message_id": ["MessageIdField", "Int"]})
    profile["history_facts"].append("sent_query")
    profile["assumptions"]["message_id"] = (
        "Two distinct query fields with finite value domain {0,7}, initially both 7. "
        "sending means entry into preparation, not an already transmitted message. "
        "set writes the addressed field atomically; its delete list exhausts the nonzero domain. "
        "The source sending condition anchors the send_query event: ID zero is required at that boundary. "
        "The preparation predicate only enables an explicit local assignment capability; no eventual "
        "assignment duty is inferred when a query is never sent. Normative generation enforces the "
        "boundary predicate; monitor generation retains violating sends. "
        "Only q0 is sent in this scenario. No query-to-transaction identity is assumed: q0 is not equated with t0. "
        "This is a finite interpretation, not a complete DNS header or transport implementation.")
    profile["definitions"] += [
        {"id": "doq.sending", "source_call": "sending", "kind": "predicate",
         "signature": {"message": "Query", "connection": "Connection"}, "fixed_arguments": {},
         "expression": all_(fact("preparing_query", arg("message"), arg("connection")),
                            {"eq": [field(arg("message"), "connection"), arg("connection")]}),
         "evidence": evidence, "assumption_ids": ["message_id"]},
        {"id": "doq.set_message_id", "source_call": "set", "kind": "operation",
         "signature": {"field": "MessageIdField", "value": "Int"}, "fixed_arguments": {"value": 0},
         "satisfaction": fact("message_id", arg("field"), arg("value")),
         "realization_capability": True,
         "argument_modes": {"field": "field_reference"}, "guard": True,
         "add": [["message_id", arg("field"), 0]], "delete": [["message_id", arg("field"), 7]],
         "evidence": evidence, "assumption_ids": ["message_id"]},
    ]
    profile["events"] += [
        {"id": "prepare-query-0", "guard": not_(fact("failed", "c0")),
         "add": [["preparing_query", "q0", "c0"]], "delete": []},
        {"id": "send-query-0", "guard": all_(fact("preparing_query", "q0", "c0"),
            not_(fact("failed", "c0")), not_(fact("closed", "c0"))),
         "semantic_event": {"name": "send_query", "arguments": {"message": "q0", "connection": "c0"}},
         "add": [["sent_query", "q0", "c0"]], "delete": [["preparing_query", "q0", "c0"]]},
    ]
