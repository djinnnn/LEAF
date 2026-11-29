"""Run S2 intake, C1–C3 generation, formal assembly and C4 readiness."""

import json
from pathlib import Path
import tomllib

from jsonschema import Draft202012Validator

from ..llm_backend import LLMBackendError, LLMMessage, load_llm_backend, load_selected_env
from .model import assemble_model, assess_readiness
from .model_format import GUIDES, SCHEMAS, TERMS
from .model_sources import Sources
from .model_terms import Vocabulary, check_rule, require, unique
from .s2_input import read_json, read_s2_result
from .semantic_structure import index_unit_structure


ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / "src/llm/llm.toml"
CONTRACTS = {stage: ROOT / "s3/contracts" / name for stage, name in (
    ("C1", "definitions_and_bindings.md"), ("C2", "behavior_and_composition.md"),
    ("C3", "normative_satisfaction.md"))}


class GenerationError(ValueError):
    """A single failed proposal, including the response available at that stage."""

    def __init__(self, stage, message, response=None, diagnostic=None):
        super().__init__(f"{stage}: {message}")
        self.stage, self.response = stage, response
        self.diagnostic = diagnostic


def validate_shape(stage, value):
    error = next(Draft202012Validator(SCHEMAS[stage]).iter_errors(value), None)
    if error:
        # Keep the console diagnostic short. The failed proposal is available separately.
        where = "/".join(map(str, error.absolute_path)) or "/"
        raise ValueError(f"{where}: {error.message[:400]}")


def propose(stage, backend, **inputs):
    instructions = "\n\n".join([CONTRACTS[stage].read_text(encoding="utf-8"), TERMS, GUIDES[stage]])
    messages = [LLMMessage("system", instructions),
                LLMMessage("user", json.dumps(inputs, ensure_ascii=False, separators=(",", ":")))]
    try:
        response = backend.generate(messages, response_schema=SCHEMAS[stage])
    except LLMBackendError as exc:
        raise GenerationError(stage, str(exc), diagnostic=exc.details) from exc
    stop = response.metadata.get("finish_reason")
    if stop not in {None, "stop"}:
        raise GenerationError(stage, f"incomplete model response ({stop})", response.content)
    try:
        value = read_json(response.content or "")
        validate_shape(stage, value)
    except (ValueError, RecursionError) as exc:
        raise GenerationError(stage, str(exc), response.content) from exc
    return value


def construct_definitions(sources, backend, shared=None):
    if shared is None:
        shared = {"definitions": [], "notes": []}
    elif isinstance(shared, list):
        shared = {"definitions": shared, "notes": []}
    require(isinstance(shared, dict) and set(shared) == {"definitions", "notes"}, "shared_definitions",
            "expected a definition list or {definitions, notes}")
    validate_shape("C1", {**shared, "bindings": []})
    library = unique(shared["definitions"], "id", "shared_definitions")
    Vocabulary(shared["definitions"])
    for note in shared["notes"]:
        require(note["target"] in library and
                (note["kind"] != "depends_on" or note["value"] in library), "shared_definitions",
                "library notes must refer to library definitions")
    reply = propose("C1", backend, indexed_units=sources.prompt, shared_definitions=shared)
    try:
        additions = unique(reply["definitions"], "id", "C1")
        for name, value in additions.items():
            require(name not in library or library[name] == value, name, "conflicts with shared definition")
            library[name] = value
        definitions = list(library.values())
        vocab = Vocabulary(definitions)
        sources.check_bindings(reply["bindings"], vocab)
    except ValueError as exc:
        raise GenerationError("C1", str(exc), reply) from exc
    return definitions, reply["bindings"], [*shared["notes"], *reply["notes"]]


def construct_behavior(sources, definitions, bindings, notes, backend):
    reply = propose("C2", backend, indexed_units=sources.prompt, definitions=definitions,
                    bindings=bindings, definition_notes=notes)
    try:
        vocab = sources.vocab
        checked = {}
        for name, rule in unique(reply["rules"], "id", "rules").items():
            used, writes, missing = check_rule(rule, vocab)
            checked[name] = (used, writes, missing + sources.check_rule_uses(rule))
    except ValueError as exc:
        raise GenerationError("C2", str(exc), reply) from exc
    return reply["rules"], reply["notes"], checked


def construct_requirements(sources, definitions, bindings, rules, notes, backend, *, rule_gaps=None):
    return propose("C3", backend, indexed_units=sources.prompt, definitions=definitions,
                   bindings=bindings, rules=rules, rule_gaps=rule_gaps or {}, model_notes=notes)


def index_structure(intake):
    bindings = {}
    for binding in intake["norm_bindings"]:
        bindings.setdefault(binding["unit_pointer"], []).append(binding)
    indexed = []
    for unit in intake["semantic_units"]:
        pointer = unit["unit_pointer"]
        try:
            indexed.append(index_unit_structure(unit, bindings.get(pointer, []), with_scopes=True))
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError(f"{pointer}: invalid indexed structure: {exc}") from exc
    return indexed


def run_s3(s2_result, backend=None, *, shared_definitions=None, verification=None,
           config=CONFIG, provider=None, env_file=None):
    intake = read_s2_result(s2_result)
    indexed = index_structure(intake)
    sources = Sources(indexed)
    if not indexed:
        model = assemble_model(intake["document_id"], sources, [], [], [], [], [])
        return model, assess_readiness(model, intake, verification)
    if backend is None:
        config = Path(config)
        if env_file is not None:
            cfg = tomllib.loads(config.read_text(encoding="utf-8"))
            selected = provider or cfg["provider"]
            require(selected in cfg["providers"], "config", f"unknown LLM provider {selected}")
            load_selected_env(Path(env_file), cfg["providers"][selected]["api_key_env"])
        backend = load_llm_backend(config, provider=provider)

    definitions, bindings, notes = construct_definitions(sources, backend, shared_definitions)
    rules, rule_notes, checked = construct_behavior(sources, definitions, bindings, notes, backend)
    notes = [*notes, *rule_notes]
    reply = construct_requirements(sources, definitions, bindings, rules, notes, backend,
                                   rule_gaps={rid: missing for rid, (_, _, missing) in checked.items() if missing})
    try:
        model = assemble_model(intake["document_id"], sources, definitions, bindings, rules,
                               reply["requirements"], notes, reply["notes"], checked_rules=checked)
    except ValueError as exc:
        raise GenerationError("assembly", str(exc), {"definitions": definitions, "bindings": bindings,
                              "rules": rules, "notes": notes, "C3": reply}) from exc
    return model, assess_readiness(model, intake, verification)
