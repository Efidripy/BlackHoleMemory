"""BHM memory search quality evaluation utility."""

from __future__ import annotations

import argparse
import json
import math
import os
import socket
import statistics
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from blackholememory.filesystem_boundaries import replace_bytes_safely
from blackholememory.local_endpoint_policy import open_local_url, read_bounded_response
from blackholememory.retrieval_metrics import compare_reports, measurement_contract, quality_metrics, score_details

GOLDEN_SCHEMA_VERSION = "bhm.memory-golden.v1"


def _percentile(values: list[float], p: float) -> float:
    """Calculate p-th percentile with linear interpolation."""
    if not values:
        return 0.0
    sorted_vals = sorted(values)
    k = (len(sorted_vals) - 1) * (p / 100.0)
    f = math.floor(k)
    c = math.ceil(k)
    if f == c:
        return float(sorted_vals[int(k)])
    return float(sorted_vals[int(f)] * (c - k) + sorted_vals[int(c)] * (k - f))


def _sanitize_error(error_text: str, token: str) -> str:
    """Prevent sensitive token string from appearing in error messages."""
    if token and token in error_text:
        return error_text.replace(token, "[REDACTED]")
    return error_text


def make_search_request(
    base_url: str,
    token: str,
    query: str,
    project: str | None,
    limit: int,
    *,
    abstain: bool = False,
    detail: str | None = None,
    projects: list[str] | None = None,
    timeout: float = 10.0,
) -> tuple[dict[str, Any] | None, int, float, str | None]:
    """Execute search request and return (response_data, response_bytes, latency_ms, error)."""
    url = f"{base_url.rstrip('/')}/bhm/search"
    payload: dict[str, Any] = {
        "query": query,
        "project": project,
        "limit": limit,
    }
    if abstain:
        payload["abstain"] = True
    if detail:
        payload["detail"] = detail
    if projects:
        payload["projects"] = projects

    body_bytes = json.dumps(payload).encode("utf-8")
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
        "X-BHM-Caller-Surface": "launcher",
    }
    if project:
        headers["X-BHM-Caller-Project"] = str(project)

    start_time = time.perf_counter()
    resp_bytes = b""
    try:
        req = urllib.request.Request(url, data=body_bytes, headers=headers, method="POST")
        with open_local_url(req, timeout=timeout) as resp:
            resp_bytes = read_bounded_response(resp, limit=4 * 1024 * 1024)
            latency_ms = (time.perf_counter() - start_time) * 1000.0
            data = json.loads(resp_bytes.decode("utf-8"))
            if not isinstance(data, dict):
                return None, len(resp_bytes), latency_ms, "Invalid JSON: response is not an object"
            return data, len(resp_bytes), latency_ms, None
    except urllib.error.HTTPError as exc:
        latency_ms = (time.perf_counter() - start_time) * 1000.0
        try:
            err_body = read_bounded_response(exc)
            byte_len = len(err_body)
        except Exception:
            byte_len = 0
        return None, byte_len, latency_ms, f"HTTP {exc.code}"
    except urllib.error.URLError as exc:
        latency_ms = (time.perf_counter() - start_time) * 1000.0
        reason_str = _sanitize_error(str(exc.reason), token)
        if "timed out" in reason_str.lower():
            err_msg = "Timeout"
        else:
            err_msg = f"Connection error: {reason_str}"
        return None, 0, latency_ms, err_msg
    except (TimeoutError, socket.timeout):
        latency_ms = (time.perf_counter() - start_time) * 1000.0
        return None, 0, latency_ms, "Timeout"
    except json.JSONDecodeError:
        latency_ms = (time.perf_counter() - start_time) * 1000.0
        return None, len(resp_bytes), latency_ms, "Invalid JSON in response"
    except Exception as exc:
        latency_ms = (time.perf_counter() - start_time) * 1000.0
        return None, 0, latency_ms, _sanitize_error(f"Request failed: {exc.__class__.__name__}", token)


def evaluate_item(
    item: dict[str, Any],
    response_data: dict[str, Any] | None,
    response_bytes: int,
    latency_ms: float,
    error: str | None,
    top: int,
    *,
    abstain: bool = False,
) -> dict[str, Any]:
    """Score single question against golden expectations and response payload."""
    item_id = str(item.get("id") or "")
    kind = str(item.get("kind") or "unknown")
    expect_route = item.get("expect_route")
    expect_none = bool(item.get("expect_none", False))
    expect_any = item.get("expect_any") or item.get("expected_ids")
    if not error and not expect_route and (
        not isinstance(response_data, dict) or not isinstance(response_data.get("memories"), list)
        or any(not isinstance(hit, dict) for hit in response_data["memories"])
    ):
        error = "Invalid search response"
    details = score_details(item, response_data, error, top)

    is_route = bool(expect_route)
    is_expect_none = expect_none
    is_expect_any = bool(expect_any and not is_route and not is_expect_none)

    top_memories: list[dict[str, Any]] = []
    top_details: list[dict[str, Any]] = []
    answerability: dict[str, Any] | None = None
    best_score: float | None = None
    route_hint: str | None = None
    rank: int | None = None
    passed = False

    if response_data is not None and error is None:
        memories = response_data.get("memories")
        if not isinstance(memories, list):
            memories = []

        route_hint = response_data.get("suggested_source")
        raw_answerability = response_data.get("answerability")
        if isinstance(raw_answerability, dict):
            answerability = raw_answerability

        for index, m in enumerate(memories[:10]):
            if isinstance(m, dict):
                metadata = m.get("metadata") if isinstance(m.get("metadata"), dict) else {}
                if index < 3:
                    top_memories.append({
                        "id": m.get("id"),
                        "title": m.get("title"),
                    })
                top_details.append({
                    "id": m.get("id"),
                    "score": m.get("score"),
                    "semantic_rank": m.get("semantic_rank", metadata.get("semantic_rank")),
                    "lexical_rank": m.get("lexical_rank", metadata.get("lexical_rank")),
                    "memory_type": m.get("memory_type", m.get("type", metadata.get("memory_type"))),
                })

        if memories and isinstance(memories[0], dict):
            raw_score = memories[0].get("score")
            if isinstance(raw_score, (int, float)):
                best_score = float(raw_score)

        if is_route:
            passed = bool(route_hint and str(route_hint).strip().lower() == str(expect_route).strip().lower())
        elif is_expect_none:
            # The legacy score tolerates weak suggestions. Explicit abstention must withhold the answer.
            status = str((answerability or {}).get("status") or "").strip().lower()
            passed = (not memories and status != "confident") if abstain else (not memories or status in ("none", "weak"))
        elif details["expected_count"]:
            rank = details["first_relevant_rank"]
            passed = rank is not None and rank <= top
        else:
            candidates = [str(x).lower() for x in (expect_any or []) if str(x).strip()]
            for idx, mem in enumerate(memories, 1):
                fields = (mem.get("id"), mem.get("title"), mem.get("content") or mem.get("snippet"))
                if any(cand in str(field or "").lower() for cand in candidates for field in fields):
                    rank = idx
                    passed = rank <= top
                    break

    return {
        **details,
        "id": item_id,
        "kind": kind,
        "is_route": is_route,
        "is_expect_none": is_expect_none,
        "is_expect_any": is_expect_any,
        "passed": passed,
        "rank": rank,
        "best_score": best_score,
        "response_bytes": response_bytes,
        "latency_ms": latency_ms,
        "top_memories": top_memories,
        "top_details": top_details,
        "answerability": answerability,
        "route_hint": route_hint,
        "error": error,
    }


def compute_metrics(results: list[dict[str, Any]], top: int) -> dict[str, Any]:
    """Calculate aggregate metrics across evaluated and route items."""
    eval_items = [it for it in results if not it["is_route"]]
    route_items = [it for it in results if it["is_route"]]

    expect_any_items = [it for it in eval_items if it["is_expect_any"]]
    expect_none_items = [it for it in eval_items if it["is_expect_none"]]

    pass_at_1_count = sum(1 for it in expect_any_items if it["rank"] == 1)
    pass_at_1 = (pass_at_1_count / len(expect_any_items)) if expect_any_items else 0.0

    pass_at_top_count = sum(1 for it in expect_any_items if it["passed"])
    pass_at_top = (pass_at_top_count / len(expect_any_items)) if expect_any_items else 0.0

    none_passed_count = sum(1 for it in expect_none_items if it["passed"])
    correct_refusal_rate = (none_passed_count / len(expect_none_items)) if expect_none_items else 0.0

    eval_passed_count = sum(1 for it in eval_items if it["passed"])
    overall_pass_rate = (eval_passed_count / len(eval_items)) if eval_items else 0.0

    request_errors = sum(1 for it in results if it["error"] is not None)

    latencies = [it["latency_ms"] for it in results]
    sizes = [it["response_bytes"] for it in results]

    mean_latency = statistics.mean(latencies) if latencies else 0.0
    p95_latency = _percentile(latencies, 95) if latencies else 0.0

    mean_bytes = statistics.mean(sizes) if sizes else 0.0
    p95_bytes = _percentile(sizes, 95) if sizes else 0.0

    # Metrics by question kind
    by_kind: dict[str, Any] = {}
    distinct_kinds = sorted({it["kind"] for it in eval_items})
    for kind in distinct_kinds:
        kind_items = [it for it in eval_items if it["kind"] == kind]
        k_any = [it for it in kind_items if it["is_expect_any"]]
        k_none = [it for it in kind_items if it["is_expect_none"]]
        k_total = len(kind_items)
        k_passed = sum(1 for it in kind_items if it["passed"])

        p1_rate = (sum(1 for it in k_any if it["rank"] == 1) / len(k_any)) if k_any else None
        pt_rate = (sum(1 for it in k_any if it["passed"]) / len(k_any)) if k_any else None
        ref_rate = (sum(1 for it in k_none if it["passed"]) / len(k_none)) if k_none else None

        by_kind[kind] = {
            "total": k_total,
            "passed": k_passed,
            "pass_rate": round(k_passed / k_total, 4) if k_total else 0.0,
            "pass_at_1": round(p1_rate, 4) if p1_rate is not None else None,
            "pass_at_top": round(pt_rate, 4) if pt_rate is not None else None,
            "correct_refusal_rate": round(ref_rate, 4) if ref_rate is not None else None,
            "request_errors": sum(1 for it in kind_items if it["error"] is not None),
        }

    route_total = len(route_items)
    route_passed = sum(1 for it in route_items if it["passed"])
    route_pass_rate = (route_passed / route_total) if route_total > 0 else 0.0

    return {
        **quality_metrics(results, top),
        "total_questions": len(results),
        "evaluated_questions": len(eval_items),
        "route_questions": route_total,
        "top_k": top,
        "pass_at_1": round(pass_at_1, 4),
        "pass_at_top": round(pass_at_top, 4),
        f"pass_at_{top}": round(pass_at_top, 4),
        "expect_none_total": len(expect_none_items),
        "expect_none_passed": none_passed_count,
        "correct_refusal_rate": round(correct_refusal_rate, 4),
        "overall_passed": eval_passed_count,
        "overall_pass_rate": round(overall_pass_rate, 4),
        "request_errors": request_errors,
        "latency_ms": {
            "p50": round(_percentile(latencies, 50), 2),
            "mean": round(mean_latency, 2),
            "p95": round(p95_latency, 2),
        },
        "response_bytes": {
            "mean": round(mean_bytes, 2),
            "p95": round(p95_bytes, 2),
        },
        "by_kind": by_kind,
        "route_items": {
            "total": route_total,
            "passed": route_passed,
            "pass_rate": round(route_pass_rate, 4),
        },
    }


def format_russian_table(summary: dict[str, Any]) -> str:
    """Format evaluation summary into Russian human-readable CLI table."""
    lines: list[str] = [
        "=" * 64,
        "Сводка оценки качества поиска памяти BHM",
        "=" * 64,
        f"Всего вопросов:          {summary.get('total_questions', 0)}",
        f"Оценено вопросов:        {summary.get('evaluated_questions', 0)}",
        f"Route-вопросов:          {summary.get('route_questions', 0)}",
        f"Ошибок запросов:         {summary.get('request_errors', 0)}",
        "",
    ]
    top_k = summary.get("top_k", 3)
    p1 = summary.get("pass_at_1", 0.0) * 100
    pt = summary.get("pass_at_top", 0.0) * 100
    ref_rate = summary.get("correct_refusal_rate", 0.0) * 100
    none_passed = summary.get("expect_none_passed", 0)
    none_total = summary.get("expect_none_total", 0)

    lines.extend([
        "Метрики качества:",
        f"  pass@1:                {p1:.1f}%",
        f"  pass@{top_k}:                {pt:.1f}%",
        f"  Корректные отказы:     {ref_rate:.1f}% ({none_passed}/{none_total})",
        "",
    ])

    if summary.get("negative_responses"):
        lines.append(f"  Ложные ответы {summary['false_answer_rate']:.1%}, уверенные ошибки {summary['false_confident_rate']:.1%}")
    if summary.get("successful_responses"):
        lines.append(f"  Деградация {summary['degraded_rate']:.1%}")
    if summary.get("exact_questions"):
        lines.append(f"  Precision@{top_k} {summary['precision_at_k']:.3f}, Recall@{top_k} {summary['recall_at_k']:.3f}, MRR {summary['mrr']:.3f}")
    lat = summary.get("latency_ms", {})
    sz = summary.get("response_bytes", {})
    lines.extend([
        "Производительность:",
        f"  Задержка (мс):         средняя: {lat.get('mean', 0.0):.1f}, p95: {lat.get('p95', 0.0):.1f}",
        f"  Размер ответа (байт):  средний: {sz.get('mean', 0.0):.1f}, p95: {sz.get('p95', 0.0):.1f}",
        "",
    ])

    by_kind = summary.get("by_kind", {})
    if by_kind:
        lines.append("Разрез по категориям (kind):")
        lines.append(f"  {'Категория':<16} {'Всего':>6} {'Пройдено':>9} {'pass@1':>9} {f'pass@{top_k}':>9} {'Отказы':>9}")
        lines.append("  " + "-" * 60)
        for kind_name, stats in sorted(by_kind.items()):
            tot = stats.get("total", 0)
            psd = stats.get("passed", 0)
            p1_str = f"{stats['pass_at_1'] * 100:.1f}%" if stats.get("pass_at_1") is not None else "-"
            pt_str = f"{stats['pass_at_top'] * 100:.1f}%" if stats.get("pass_at_top") is not None else "-"
            ref_str = f"{stats['correct_refusal_rate'] * 100:.1f}%" if stats.get("correct_refusal_rate") is not None else "-"
            lines.append(f"  {kind_name:<16} {tot:>6} {psd:>9} {p1_str:>9} {pt_str:>9} {ref_str:>9}")
        lines.append("")

    route_stats = summary.get("route_items", {})
    if route_stats.get("total", 0) > 0:
        lines.append("Route-вопросы (вне основного зачёта):")
        r_tot = route_stats.get("total", 0)
        r_psd = route_stats.get("passed", 0)
        r_rate = route_stats.get("pass_rate", 0.0) * 100
        lines.append(f"  Всего: {r_tot}, совпало: {r_psd} ({r_rate:.1f}%)")
        lines.append("")

    lines.append("=" * 64)
    return "\n".join(lines)


def run_evaluation(
    golden_data: dict[str, Any],
    *,
    base_url: str,
    token: str,
    top: int = 3,
    limit: int = 10,
    abstain: bool = False,
    detail: str | None = None,
    timeout: float = 10.0,
) -> dict[str, Any]:
    """Run full evaluation over golden questions dataset."""
    items = golden_data.get("items") or []
    contract = measurement_contract(items, top=top, limit=limit, abstain=abstain, detail=detail, timeout=timeout)
    item_results: list[dict[str, Any]] = []

    for item in items:
        query = str(item.get("q") or item.get("query") or "")
        project = item.get("project")
        resp_data, resp_bytes, latency, error = make_search_request(
            base_url=base_url,
            token=token,
            query=query,
            project=project,
            limit=limit,
            abstain=abstain,
            detail=detail,
            projects=item.get("projects"),
            timeout=timeout,
        )
        scored = evaluate_item(
            item=item,
            response_data=resp_data,
            response_bytes=resp_bytes,
            latency_ms=latency,
            error=error,
            top=top,
            abstain=abstain,
        )
        item_results.append(scored)

    summary = compute_metrics(item_results, top=top)
    summary["refusal_policy"] = "empty_nonconfident" if abstain else "legacy_weak_or_empty"

    for row in item_results:
        row["latency_ms"] = round(row["latency_ms"], 2)
    return {"measurement": contract, "summary": summary, "items": item_results}


def _save(path: str, data: dict) -> None:
    replace_bytes_safely(Path(path), json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False).encode("utf-8"))


def main(argv: list[str] | None = None) -> int:
    """CLI entry point."""
    parser = argparse.ArgumentParser(
        description="BHM memory search quality evaluation utility."
    )
    parser.add_argument("--base-url", default="http://127.0.0.1:8000", help="Base URL for BHM service")
    parser.add_argument("--golden", required=True, help="Path to golden questions JSON file")
    parser.add_argument("--baseline", help="Report recorded with the same questions and settings")
    parser.add_argument("--comparison-out", help="Write only content-free aggregate metrics and paired deltas")
    parser.add_argument("--out", default=None, help="Path to output JSON evaluation report")
    parser.add_argument("--top", type=int, default=3, help="Top-K cutoff for pass@K (default: 3)")
    parser.add_argument("--limit", type=int, default=10, help="Search memory limit (default: 10)")
    parser.add_argument("--abstain", action="store_true", default=False, help="Enable abstain in requests")
    parser.add_argument("--detail", choices=["compact", "full"], default=None, help="Detail mode (compact/full)")
    parser.add_argument("--timeout", type=float, default=10.0, help="Request timeout in seconds (default: 10.0)")
    parser.add_argument("--token-env", default="BHM_CALLER_TOKEN", help="Env variable name containing caller token")

    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else 2
        return code

    golden_path = Path(args.golden)
    if not golden_path.is_file():
        sys.stderr.write(f"Error: Golden file not accessible: {args.golden}\n")
        return 2

    try:
        content = golden_path.read_text(encoding="utf-8-sig")
        golden_data = json.loads(content)
    except (OSError, json.JSONDecodeError) as exc:
        sys.stderr.write(f"Error reading golden file: {exc}\n")
        return 2

    if not isinstance(golden_data, dict) or golden_data.get("schema") != GOLDEN_SCHEMA_VERSION:
        sys.stderr.write(f"Error: Golden file must have schema {GOLDEN_SCHEMA_VERSION!r}\n")
        return 2

    if not isinstance(golden_data.get("items"), list):
        sys.stderr.write("Error: Golden file 'items' must be a list\n")
        return 2

    token = os.environ.get(args.token_env)
    if not token:
        sys.stderr.write(f"Error: Token environment variable {args.token_env!r} is not set or empty\n")
        return 2

    try:
        if args.comparison_out and not args.baseline:
            raise ValueError("--comparison-out requires --baseline")
        paths = [Path(x).resolve() for x in (args.golden, args.baseline, args.out, args.comparison_out) if x]
        if len(set(paths)) != len(paths):
            raise ValueError("Inputs and outputs must use distinct paths")
        settings = dict(top=args.top, limit=args.limit, abstain=args.abstain, detail=args.detail, timeout=args.timeout)
        if args.baseline:
            baseline = json.loads(Path(args.baseline).read_text(encoding="utf-8-sig"))
            if not isinstance(baseline, dict) or baseline.get("measurement") != measurement_contract(golden_data["items"], **settings):
                raise ValueError("Baseline corpus or settings differ from current run")
        report = run_evaluation(golden_data, base_url=args.base_url, token=token, **settings)
        if args.baseline:
            report["comparison"] = compare_reports(baseline, report)
            if args.comparison_out:
                _save(args.comparison_out, report["comparison"])
        if args.out:
            _save(args.out, report)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        sys.stderr.write(f"Evaluation failed: {_sanitize_error(str(exc), token)}\n")
        return 2

    table_text = format_russian_table(report["summary"])
    print(table_text)
    if args.baseline:
        print(json.dumps(report["comparison"], ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
