"""Run public, delivered S2 sections through the actual configured backend once each."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import sys
import tomllib

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from src.llm_backend import LLMResponse, load_llm_backend, load_selected_env
from src.s3.runtime import GenerationError, run_s3


def save(path, value):
    with path.open("x", encoding="utf-8") as f:
        json.dump(value, f, ensure_ascii=False, indent=2, allow_nan=False)
        f.write("\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--sections", nargs="+", required=True)
    parser.add_argument("--provider", required=True)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--env-file", type=Path)
    parser.add_argument("--jobs", type=int, default=1)
    parser.add_argument("--timeout", type=int, help="transport timeout in seconds per stage")
    parser.add_argument("--reuse", type=Path, nargs="+", default=[],
                        help="reuse archived responses for identical official section inputs; record their origin")
    parser.add_argument("--offline", action="store_true", help="require archived responses for every stage")
    parser.add_argument("--generate-from", choices=("C2","C3"),
                        help="isolate a later generation stage using validated archived upstream proposals")
    args = parser.parse_args()
    config = tomllib.loads(args.config.read_text())["providers"][args.provider]
    if args.env_file and not args.offline:
        load_selected_env(args.env_file, config["api_key_env"])
    data = json.loads(args.input.read_text())
    sections = {r["target"]["section"]["number"]: (i, r) for i, r in enumerate(data["runs"]) if r["delivered"]}
    if not set(args.sections) <= sections.keys() or len(set(args.sections)) != len(args.sections):
        parser.error("expected distinct, formally delivered section numbers")
    args.output.mkdir(parents=True, exist_ok=False)

    def generate(number):
        i, run = sections[number]
        folder = args.output / number
        folder.mkdir()
        save(folder / "s2.json", {k: data[k] for k in ("stage", "variant", "document_id")} | {"runs": [run]})
        backend = None if args.offline else load_llm_backend(args.config, provider=args.provider)
        if backend and args.timeout is not None:
            if args.timeout <= 0:
                parser.error("--timeout must be positive")
            backend.timeout = args.timeout
        steps = iter(("C1", "C2", "C3"))

        class Capture:
            def generate(self, messages, *, response_schema):
                stage = next(steps)
                prompt = json.dumps([[m.role,m.content] for m in messages] + [response_schema], sort_keys=True)
                digest = hashlib.sha256(prompt.encode()).hexdigest()
                upstream = bool(args.generate_from and stage < args.generate_from)
                for root in args.reuse:
                    if args.generate_from and not upstream:
                        break
                    previous = root / number
                    snapshot = previous / (stage + ".json")
                    if not snapshot.exists() or (previous/"s2.json").read_bytes() != (folder/"s2.json").read_bytes():
                        continue
                    archived = json.loads(snapshot.read_text())
                    if archived["model"] != config["model"]:
                        continue
                    if not args.offline and not upstream and archived.get("input_sha256",digest) != digest:
                        continue
                    # Offline revalidation keeps the historical response and request
                    # fingerprint even when the current generator instructions differ.
                    save(folder / (stage + ".json"), archived | {"replayed_from":str(snapshot),
                                                                 "validation_input_sha256":digest})
                    return LLMResponse(archived["content"],archived["model"],
                                       metadata={"finish_reason":archived["finish_reason"]})
                if backend is None or upstream:
                    raise GenerationError(stage, "missing archived response for this prompt")
                response = backend.generate(messages, response_schema=response_schema)
                save(folder / (stage + ".json"), {"model": response.model, "input_sha256": digest, "content": response.content,
                     "finish_reason": response.metadata.get("finish_reason"), "usage": response.metadata.get("usage")})
                return response

        record = {"section": number, "source_run": i, "provider": args.provider, "model": config["model"]}
        try:
            model, readiness = run_s3(folder / "s2.json", Capture())
            save(folder / "delivery.json", {"stage": "S3", "status": "constructed",
                                          "model": model, "readiness": readiness})
            record.update(status="constructed", modeling_ready=sum(t["modeling_ready"] for t in readiness["targets"]))
        except GenerationError as error:
            record.update(status="blocked", stage=error.stage, reason=str(error))
        except (ValueError, KeyError, TypeError) as error:
            record.update(status="blocked", stage="runtime", reason=str(error))
        save(folder / "generation.json", record)
        print(number, record["status"], record.get("stage", ""), flush=True)
        return record

    with ThreadPoolExecutor(max_workers=args.jobs) as pool:
        rows = list(pool.map(generate, args.sections))
    save(args.output / "generation.json", rows)


if __name__ == "__main__":
    main()
