#!/usr/bin/env python3
"""读取结构化 S2 的复核/审阅裁决，有限次重提取；不修改原结果或冻结代码。"""

import argparse
import csv
from datetime import datetime, timezone
import json
from pathlib import Path
import tomllib

from review_requirements import load_cases, file_hash, flatten
# 从新位置加载对应阶段的脚本。
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))

from run_s2 import (ROOT, MeasuredBackend, load_selected_env, load_llm_backend,
                               GraphRetriever, LLMBackendError, _checkpoint)
from structured_requirement_pipeline import StructuredRequirementPipeline
from review_output import parse_review_output
from review_statistics import candidate_sha256, pipeline_review_rows, summarize_reviews, ratio


def prepare(args):
    """先验证版本和意见的候选绑定；审阅裁决与模型旧判断分别保留，不伪造历史。"""
    source, _, graph, selected = load_cases(args.source, args.cases)
    reviews = json.loads(args.review.read_text())
    baseline = json.loads(args.baseline.read_text())
    for item in baseline['snapshots']:
        if (file_hash(Path(item['source'])) != item['sha256']
                or file_hash(args.baseline.parent / item['snapshot']) != item['sha256']):
            raise ValueError('frozen core changed')
    for item in baseline['dependency_fingerprints']:
        if file_hash(Path(item['source'])) != item['sha256']:
            raise ValueError('frozen dependency changed')
    if (reviews['source_s2_sha256'] != file_hash(args.source)
            or reviews['source_graph_sha256'] != source['source_graph_sha256']
            or reviews['cases_sha256'] != file_hash(args.cases)
            or reviews['review_prompt_sha256'] != baseline['review_prompt_sha256']):
        raise ValueError('review source or frozen prompt mismatch')
    # 一个候选只取一次有效复核，避免在多次重复判断中静默挑选有利结果。
    rows = {}
    for row in reviews['reviews']:
        if row['anchor_id'] in rows or row['status'] != 'reviewed':
            raise ValueError('require one completed review per anchor')
        rows[row['anchor_id']] = row
    adjudication = json.loads(args.adjudication.read_text()) if args.adjudication else None
    if adjudication and (adjudication['source_review_sha256'] != file_hash(args.review)
                         or adjudication['frozen_review_prompt_sha256'] != baseline['review_prompt_sha256']
                         or adjudication['adjudicated_decision'] != 'revise'):
        raise ValueError('adjudication is not bound to this review')
    pipeline = StructuredRequirementPipeline(backend=None, retriever=GraphRetriever(graph))
    prepared = []
    adjudication_used = False
    for _, anchor, units, context, _ in selected:
        row = rows[anchor.id]
        if row['candidate_sha256'] != candidate_sha256(units):
            raise ValueError('review candidate mismatch')
        feedback, origin = row['report'], 'model_review'
        if adjudication and anchor.id == adjudication['anchor_id']:
            if adjudication['candidate_sha256'] != candidate_sha256(units):
                raise ValueError('adjudication candidate mismatch')
            adjudication_used = True
            origin = adjudication['adjudication_origin']
            feedback = {'decision': 'revise', 'issues': [{
                'target_path': adjudication['candidate_paths'][-1],
                'evidence': [adjudication['source_evidence']],
                'problem': '\n'.join(adjudication['reasoning']),
            }]}
        if feedback['decision'] != 'revise':
            continue
        context = context + row['review_trace']
        sources = {anchor.block_id: graph.blocks[anchor.block_id].text}
        for entry in context:
            for result in entry.get('tool_results', []):
                pipeline.extractor._collect_sources(result['result'], sources)
        candidate = {'semantic_units': [{k: u[k] for k in ('requirement', 'evidence', 'issues')}
                                        for u in units]}
        parse_review_output(json.dumps(feedback), candidate=candidate,
                            evidence={k: {'text': v} for k, v in sources.items()})
        prepared.append((anchor, units, context, feedback, origin, row['report']))
    if not prepared or (adjudication and not adjudication_used):
        raise ValueError('no repair candidates or adjudication outside selection')
    return source, graph, baseline, prepared


def save(directory, payload):
    """每个阶段保存候选；统计只计本轮实际新复核，不把输入意见算作一次模型调用。"""
    rounds = pipeline_review_rows(payload['anchor_runs'])
    payload['review_rounds'] = rounds
    payload['review_statistics'] = summarize_reviews(rounds)
    runs = payload['anchor_runs']
    accepted = [r for r in runs if r['status'] == 'accepted']
    payload['semantic_units'] = [u for r in accepted
                                 for u in r['attempts'][-1]['extraction']['semantic_units']]
    payload['statistics'] = {'scheduled_anchors': len(runs), 'accepted_anchors': len(accepted),
        'acceptance_rate': ratio(len(accepted), len(runs)),
        'api_requests': len(payload['request_metrics']),
        'api_failed_requests': sum(m['status'] == 'failed' for m in payload['request_metrics'])}
    _checkpoint(directory / 'results.json', payload)
    summary = {'status': payload['status'], 'requested_model': payload['requested_model'],
               'review_prompt_sha256': payload['review_prompt_sha256'],
               **flatten(payload['statistics']), **flatten(payload['review_statistics'], 'review')}
    # 这不是修正后正确率：新候选尚未获得独立参考标注，一致率保持 null。
    rows = [{k: r.get(k) for k in ('anchor_id', 'attempt_index', 'candidate_sha256',
                                   'status', 'decision', 'eligible')} for r in rounds]
    for name, data, fields in [('summary.csv', [summary], list(summary)),
                              ('reviews.csv', rows, ['anchor_id', 'attempt_index',
                               'candidate_sha256', 'status', 'decision', 'eligible'])]:
        temporary = directory / (name + '.tmp')
        with temporary.open('w', encoding='utf-8', newline='') as stream:
            writer = csv.DictWriter(stream, fieldnames=fields)
            writer.writeheader()
            writer.writerows(data)
        temporary.replace(directory / name)


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('source', type=Path)
    for flag in ('cases', 'review', 'baseline', 'output-dir'):
        cli.add_argument('--' + flag, type=Path, required=True)
    cli.add_argument('--adjudication', type=Path)
    cli.add_argument('--config', type=Path, default=ROOT / 'src/llm/llm.toml')
    cli.add_argument('--env-file', type=Path)
    cli.add_argument('--max-repairs', type=int, default=2, help='每条最多生成几版新候选')
    cli.add_argument('--max-rounds', type=int, default=12)
    cli.add_argument('--max-requests', type=int, default=72)
    args = cli.parse_args(argv)
    if args.output_dir.exists() or min(args.max_repairs, args.max_rounds, args.max_requests) < 1:
        raise ValueError('choose new output directory and positive limits')
    source, graph, baseline, prepared = prepare(args)
    config = tomllib.loads(args.config.read_text())
    if args.env_file:
        load_selected_env(args.env_file, config['providers'][config['provider']]['api_key_env'])
    raw = load_llm_backend(args.config)
    if (raw.model != baseline['test_plan']['requested_model']
            or raw.schema_mode != baseline['test_plan']['schema_mode']):
        raise ValueError('backend differs from frozen test configuration')
    backend = MeasuredBackend(raw, args.max_requests)
    pipeline = StructuredRequirementPipeline(backend=backend, retriever=GraphRetriever(graph),
                                            max_rounds=args.max_rounds)
    if pipeline.reviewer.prompt_sha256 != baseline['review_prompt_sha256']:
        raise ValueError('review prompt differs from frozen version')
    payload = {'schema_version': 1, 'stage': 'S2_repair_experiment', 'status': 'running',
        'runner_sha256': file_hash(Path(__file__)),
        'source_graph': source['source_graph'], 'source_graph_sha256': source['source_graph_sha256'],
        'inputs': {k: {'path': str(v.resolve()), 'sha256': file_hash(v)} for k, v in
                   [('source', args.source), ('cases', args.cases), ('review', args.review),
                    ('baseline', args.baseline), ('adjudication', args.adjudication)] if v},
        'prompt_sha256': pipeline.extractor.prompt_sha256,
        'review_prompt_sha256': pipeline.reviewer.prompt_sha256,
        'requested_model': raw.model, 'schema_mode': raw.schema_mode,
        'max_repairs': args.max_repairs, 'max_rounds': args.max_rounds,
        'max_requests': args.max_requests, 'request_metrics': backend.metrics,
        'started_at': datetime.now(timezone.utc).isoformat(), 'finished_at': None,
        'anchor_runs': [{'anchor_id': a.id, 'status': 'not_started', 'attempts': [],
                         'original_semantic_units': u, 'original_review': old,
                         'input_feedback': feedback, 'feedback_origin': origin}
                        for a, u, _, feedback, origin, old in prepared]}
    args.output_dir.mkdir(parents=True, exist_ok=False)
    # 修正指令也保存快照；冻结的是复核器，本轮修正使用当前提取器且单独记录版本。
    _checkpoint(args.output_dir / 'extraction_prompt.json', {'text': pipeline.extractor.prompt,
                'sha256': pipeline.extractor.prompt_sha256})
    save(args.output_dir, payload)
    try:
        for record, (anchor, units, context, feedback, _, _) in zip(payload['anchor_runs'], prepared):
            print(f"repair {anchor.id}", flush=True)
            record['status'], history = 'running', []
            try:
                for number in range(1, args.max_repairs + 1):
                    candidate = {'semantic_units': [{k: u[k] for k in ('requirement', 'evidence', 'issues')}
                                                    for u in units]}
                    attempt = {'index': number, 'stage': 'extraction',
                               'extraction_trace': [], 'review_trace': []}
                    record['attempts'].append(attempt)
                    save(args.output_dir, payload)
                    extracted = pipeline.extractor.extract(anchor, trace=attempt['extraction_trace'],
                        context_trace=context, feedback={'candidate': candidate,
                                                        'review': feedback, 'history': history})
                    attempt.update(extraction=extracted, stage='review')
                    context = context + attempt['extraction_trace']
                    units = extracted['semantic_units']
                    save(args.output_dir, payload)
                    report = pipeline.reviewer.review(anchor, units, context_trace=context,
                                                       trace=attempt['review_trace'])
                    attempt.update(review=report, stage='reviewed')
                    context = context + attempt['review_trace']
                    if report['decision'] == 'pass':
                        record['status'] = 'accepted' if units and not any(u['issues'] for u in units) else 'unresolved'
                    elif report['decision'] == 'unresolved':
                        record['status'] = 'unresolved'
                    elif number == args.max_repairs:
                        record['status'] = 'needs_revision'
                    save(args.output_dir, payload)
                    if record['status'] != 'running':
                        break
                    history = history + [{'candidate': candidate, 'review': feedback}]
                    feedback = report
            except (ValueError, TypeError, RuntimeError, RecursionError) as error:
                record.update(status='failed', error_type=type(error).__name__)
                if isinstance(error, LLMBackendError):
                    record['backend_error'] = {k: v for k, v in error.details.items()
                                              if k in ('category', 'http_status', 'cause_type')}
                    raise
                record['validation_error'] = str(error)
            finally:
                save(args.output_dir, payload)
        payload['status'] = 'completed' if all(r['status'] == 'accepted' for r in payload['anchor_runs']) else 'partial'
    except KeyboardInterrupt:
        payload['status'] = 'interrupted'
    except (LLMBackendError, OSError):
        payload['status'] = 'failed'
    finally:
        for record in payload['anchor_runs']:
            if record['status'] == 'running':
                record['status'] = 'interrupted' if payload['status'] == 'interrupted' else 'failed'
        payload['finished_at'] = datetime.now(timezone.utc).isoformat()
        save(args.output_dir, payload)
    print(json.dumps({'status': payload['status'], 'statistics': payload['statistics'],
                      'output_dir': str(args.output_dir)}, ensure_ascii=False))
    return 0 if payload['status'] == 'completed' else 1


if __name__ == '__main__':
    raise SystemExit(main())
