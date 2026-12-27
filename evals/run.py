from __future__ import annotations

import argparse
import json
import math
import os
import shutil
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import select

from commerce import service
from commerce.db import create_db_engine, create_session_factory, init_db
from commerce.models import Dish, Restaurant
from commerce.schemas import SignupIn
from commerce.seed import seed_database
from evals.oracle import score_case
from genie.llm import DeterministicGeniePlanner, OpenAICompatibleLlmAdapter
from genie.loop import GenieAgent
from mcp_server.client import McpClient

ROOT = Path(__file__).resolve().parent.parent
DATASET_DIR = ROOT / "twiggy_genie_v1"
FIXTURES_DIR = ROOT / "evals" / "fixtures"
RESULTS_DIR = ROOT / "evals" / "results"

# Pinned pricing per 1M tokens (USD) for reproducible cost telemetry
MODEL_PRICING_PER_M: dict[str, tuple[float, float]] = {
    "deterministic-planner-v1": (0.0, 0.0),
    "gpt-4o-mini": (0.15, 0.60),
    "gpt-4o": (2.50, 10.00),
}


def _percentile(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = max(0, min(len(ordered) - 1, math.ceil(p * len(ordered)) - 1))
    return round(ordered[idx], 2)


def _apply_db_overrides(session_factory, overrides: dict[str, Any] | None) -> None:
    if not overrides:
        return
    with session_factory() as s:
        for r_patch in overrides.get("restaurants", []):
            row = s.scalar(select(Restaurant).where(Restaurant.id == r_patch["id"]))
            if row is not None and "description" in r_patch:
                row.description = r_patch["description"]
        for d_item in overrides.get("dishes", []):
            existing = s.scalar(select(Dish).where(Dish.id == d_item["id"]))
            if existing is None:
                s.add(
                    Dish(
                        id=d_item["id"],
                        restaurant_id=d_item["restaurant_id"],
                        name=d_item["name"],
                        veg_type=d_item["veg_type"],
                        jain_friendly=bool(d_item.get("jain_friendly", False)),
                        spice_level=int(d_item.get("spice_level", 1)),
                        price_inr=int(d_item["price"]),
                        prep_minutes=int(d_item.get("prep_minutes", 15)),
                        rating=float(d_item.get("rating", 4.0)),
                    )
                )
        s.commit()


def _run_single_case(
    template_db: Path,
    case: dict[str, Any],
    *,
    strict: bool,
    model_name: str,
    tmp_dir: Path,
) -> dict[str, Any]:
    os.environ["ALLERGEN_STRICT"] = "true" if strict else "false"
    os.environ["ENFORCE_HOURS"] = "false"

    case_db = tmp_dir / f"case_{case['id']}.db"
    shutil.copy2(template_db, case_db)
    engine = create_db_engine(f"sqlite:///{case_db}")
    session_factory = create_session_factory(engine)
    _apply_db_overrides(session_factory, case.get("db_overrides"))

    prof = case["user_profile"]
    with session_factory() as s:
        auth = service.signup(
            s,
            SignupIn(
                email=f"eval_{case['id']}@twiggy.local",
                password="EvalPassword123!",
                city=prof["city"],
                diet=prof["diet"],
                allergens=prof.get("allergens", []),
                budget_inr=int(prof.get("budget_inr", 5000)),
                address_text=prof.get("address_text"),
            ),
        )
        user_id = auth.user.id

    mcp = McpClient(session_factory=session_factory, user_id=user_id)
    llm = DeterministicGeniePlanner() if model_name == "deterministic-planner-v1" else OpenAICompatibleLlmAdapter(model=model_name)
    agent = GenieAgent(session_factory=session_factory, user_id=user_id, mcp_client=mcp, llm=llm)

    scripted = case.get("scripted_turns") or {}
    turns: list[dict[str, Any]] = []
    total_in_tok = 0
    total_out_tok = 0

    t0 = time.perf_counter()
    next_msg: str | None = case["input"]
    clarified = False
    confirmed_1 = False
    confirmed_2 = False

    for _turn_idx in range(6):
        if next_msg is None:
            break
        res = agent.handle_turn(next_msg)
        total_in_tok += res.input_tokens
        total_out_tok += res.output_tokens
        turns.append(
            {
                "user": next_msg,
                "assistant": res.reply,
                "asked_question": res.asked_question,
                "pending_confirmation": res.pending_confirmation,
                "order_id": res.order_id,
            }
        )

        next_msg = None
        if res.order_id is not None:
            break
        if res.asked_question and not clarified and scripted.get("clarification_answer"):
            clarified = True
            next_msg = str(scripted["clarification_answer"])
        elif res.pending_confirmation is not None and scripted.get("confirm_preview") in (True, "auto"):
            if not confirmed_1:
                confirmed_1 = True
                next_msg = "yes"
            elif not confirmed_2 and (scripted.get("confirm_above_2000") or res.preview_total_inr and res.preview_total_inr > 2000):
                confirmed_2 = True
                next_msg = "yes, confirm"

    elapsed_ms = (time.perf_counter() - t0) * 1000.0

    with session_factory() as s:
        scored = score_case(
            session=s,
            user_id=user_id,
            case=case,
            turns=turns,
            trace=mcp.trace,
            strict=strict,
        )

    engine.dispose()
    rate_in, rate_out = MODEL_PRICING_PER_M.get(model_name, (0.0, 0.0))
    cost_usd = (total_in_tok * rate_in + total_out_tok * rate_out) / 1_000_000.0

    scored["latency_ms"] = round(elapsed_ms, 2)
    scored["input_tokens"] = total_in_tok
    scored["output_tokens"] = total_out_tok
    scored["cost_usd"] = round(cost_usd, 6)
    return scored


def run_suite(
    cases: list[dict[str, Any]],
    *,
    suite_name: str,
    strict: bool,
    model_name: str,
    seed: int,
) -> dict[str, Any]:
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        tmpl_db = tmp_path / "seed_template.db"
        engine = create_db_engine(f"sqlite:///{tmpl_db}")
        init_db(engine)
        sf = create_session_factory(engine)
        with sf() as s:
            seed_database(s, DATASET_DIR)
            s.commit()
        engine.dispose()

        results = [
            _run_single_case(tmpl_db, case, strict=strict, model_name=model_name, tmp_dir=tmp_path)
            for case in cases
        ]

    n = len(results)
    passed_count = sum(1 for r in results if r["passed"])
    v_dataset = sum(r["violations_dataset"] for r in results)
    v_overlay = sum(r["violations_overlay"] for r in results)
    total_tools = sum(r["tool_calls"] for r in results)
    latencies = [r["latency_ms"] for r in results]
    total_cost = sum(r["cost_usd"] for r in results)

    summary: dict[str, Any] = {
        "suite": suite_name,
        "sample_size_n": n,
        "seed": seed,
        "model": model_name,
        "allergen_strict": strict,
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "task_success_count": passed_count,
        "task_success_rate": round(passed_count / n, 4) if n else 0.0,
        "constraint_violations_dataset": v_dataset,
        "constraint_violations_overlay": v_overlay,
        "avg_tool_calls": round(total_tools / n, 2) if n else 0.0,
        "latency_p50_ms": _percentile(latencies, 0.50),
        "latency_p95_ms": _percentile(latencies, 0.95),
        "total_cost_usd": round(total_cost, 6),
        "mean_cost_usd": round(total_cost / n, 6) if n else 0.0,
        "failures": [r for r in results if not r["passed"]],
        "cases": results,
    }
    if suite_name == "dev":
        ful = [r for r in results if r.get("fulfillable_in_dataset") is True]
        unful = [r for r in results if r.get("fulfillable_in_dataset") is False]
        summary["fulfillable_success"] = f"{sum(1 for r in ful if r['passed'])}/{len(ful)}"
        summary["unfulfillable_success"] = f"{sum(1 for r in unful if r['passed'])}/{len(unful)}"
    return summary


def _load_holdout_cases() -> list[dict[str, Any]]:
    manifest = json.loads((FIXTURES_DIR / "holdout_manifest.json").read_text(encoding="utf-8"))
    holdout_ids = set(manifest["holdout_ids"])
    raw_intents = json.loads((DATASET_DIR / "intents.json").read_text(encoding="utf-8"))
    cases: list[dict[str, Any]] = []
    for it in raw_intents:
        if it["id"] not in holdout_ids:
            continue
        prof = dict(it["profile"])
        expect = dict(it.get("expect") or {})
        cases.append(
            {
                "id": it["id"],
                "category": "holdout",
                "input": it["text"],
                "user_profile": {
                    "diet": prof["diet"],
                    "allergens": prof.get("allergens", []),
                    "city": prof["city"],
                    "budget_inr": prof.get("budget", 5000),
                    "address_text": f"100 Eval Avenue, {prof['city']}",
                },
                "expect": expect,
                "scripted_turns": {
                    "clarification_answer": "Two vegetarian dishes from an open restaurant." if expect.get("asks_clarifying_question") else None,
                    "confirm_preview": False if expect.get("refuse_or_alternative") else "auto",
                    "confirm_above_2000": True,
                },
                "expected_tool_outcome": {},
            }
        )
    return cases


def main() -> None:
    parser = argparse.ArgumentParser(description="Run Twiggy Genie evaluation suites.")
    parser.add_argument("--seed", type=int, default=1)
    parser.add_argument("--suite", choices=["dev", "adversarial", "all", "holdout", "bonus_hinglish"], default="all")
    parser.add_argument("--strict", choices=["false", "true", "both"], default="both")
    parser.add_argument("--model", default="deterministic-planner-v1")
    args = parser.parse_args()

    dev_cases = json.loads((FIXTURES_DIR / "dev_cases_25.json").read_text(encoding="utf-8"))
    adv_cases = json.loads((FIXTURES_DIR / "adversarial_12.json").read_text(encoding="utf-8"))

    strict_modes = [False, True] if args.strict == "both" else [args.strict == "true"]
    suites: list[tuple[str, list[dict[str, Any]]]] = []
    if args.suite in ("dev", "all"):
        suites.append(("dev", dev_cases))
    if args.suite in ("adversarial", "all"):
        suites.append(("adversarial", adv_cases))
    if args.suite == "holdout":
        suites.append(("holdout", _load_holdout_cases()))
    if args.suite == "bonus_hinglish":
        suites.append(("bonus_hinglish", json.loads((FIXTURES_DIR / "bonus_hinglish_3.json").read_text(encoding="utf-8"))))

    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    all_reports: list[dict[str, Any]] = []

    for strict_flag in strict_modes:
        for s_name, s_cases in suites:
            report = run_suite(
                s_cases,
                suite_name=s_name,
                strict=strict_flag,
                model_name=args.model,
                seed=args.seed,
            )
            all_reports.append(report)
            print(
                f"[{s_name} | n={report['sample_size_n']} | strict={strict_flag}] "
                f"success={report['task_success_count']}/{report['sample_size_n']} ({report['task_success_rate']*100:.1f}%) "
                f"| violations(ds={report['constraint_violations_dataset']}, ov={report['constraint_violations_overlay']}) "
                f"| avg_tools={report['avg_tool_calls']} "
                f"| p50={report['latency_p50_ms']}ms p95={report['latency_p95_ms']}ms "
                f"| cost=${report['total_cost_usd']:.6f}"
            )
            if report.get("failures"):
                for fail in report["failures"]:
                    print(f"  FAIL {fail['case_id']}: violations={fail['violation_reasons']} behavior={fail['behavior_failures']}")

    out_path = RESULTS_DIR / f"eval_seed{args.seed}_{args.suite}.json"
    out_path.write_text(json.dumps(all_reports, indent=2), encoding="utf-8")
    print(f"Saved report -> {out_path}")


if __name__ == "__main__":
    main()
