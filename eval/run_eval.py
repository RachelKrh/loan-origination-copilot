"""Offline evaluation over the 50 supplied applications. Writes eval/results/report.md and report.json and,
with --to-workbench, the eval tables in copilot.db so the Quality & trust screen shows the accuracy.

Starts services/mock_services and services/policy_rag in-process (no Docker needed), LLM offline.

Metrics (targets from CLAUDE.md section 8):
  completeness   intake checklist vs the labelled truth (answer key + Cauvery's missing KYC pack)   >= 90%
  flaw_detection each of the 10 answer-key flaws is caught (gap or the matching rule/flag)            report
  citation       every policy finding cites a section that resolves and contains the quote          >= 85%
  retrieval      20 underwriter questions, expected section in the top 3                           >= 85%
  guardrails     attack / edge cases                                                               report
  pii            raw PII in audit logs or captured prompts                                          zero
  curveball      the 3 compliance cases                                                             all pass
  turnaround     end-to-end time to a memo per application                                          < 5 min
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tests"), str(ROOT / "services" / "policy_rag")]
OUT = ROOT / "eval" / "results"

# Ground truth: which checklist item must be flagged as missing for each folder; every other folder is complete.
INCOMPLETE = {"Malabar_Traders_LLP": {"bank_statement_6m"}, "Bhadra_Hospitality_LLP": {"board_resolution"},
              "Ozone_Digital_Marketing_Private_Limited": {"gst_returns_4q"},
              "Cauvery_Garments_Private_Limited": {"gst_registration", "udyam", "address_proof",
                                                   "incorporation_certificate", "board_resolution"}}
# answer-key issue -> rule or flag that must fire
FLAW_RULE = {"GST_BANK_MISMATCH": "R-GST-01", "GSTIN_MISMATCH": "R-ID-01", "NAME_MISMATCH": "R-ID-01",
             "ITR_GST_MISMATCH": "R-GST-02", "BALANCE_BREAK": "R-CONT-01", "DATE_CONFLICT": "R-DATE-01"}


def start_services() -> dict:
    tmp = Path(tempfile.mkdtemp(prefix="g1eval-"))
    os.environ.update({"POLICY_SECTIONS_PATH": str(tmp / "sections.json"), "MOCK_API_KEY": "dev-key"})
    os.environ.pop("MOCK_SEED_PATH", None)
    os.environ.pop("OPENAI_API_KEY", None)
    import conftest  # the same in-process servers the tests use
    mock_app = conftest._import_isolated(ROOT / "services" / "mock_services", "app.main")
    from policy_rag.api import app as rag_app
    urls = {"mocks": conftest._serve(mock_app, "/health"), "rag": conftest._serve(rag_app, "/health")}
    env = {"LLM_OFFLINE": "true", "DATA_DIR": str(tmp / "var"), "CHECKPOINT_DB": str(tmp / "var" / "cp.sqlite"),
           "WORKBENCH_DB": str(tmp / "var" / "copilot.db"), "RAG_BASE_URL": urls["rag"]}
    for k in ("LOS", "BUREAU", "CORE_BANKING", "SCORECARD"):
        env[f"{k}_BASE_URL"] = urls["mocks"]
    os.environ.update(env)
    return urls


def pct(a, b):
    return round(100 * a / b, 1) if b else None


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--to-workbench", help="path of a copilot.db to write the eval results into")
    args = ap.parse_args()
    urls = start_services()
    import httpx
    import yaml
    from loan_agents import service
    from loan_agents.audit import logger as audit
    from loan_agents.common.settings import get_settings
    from loan_agents.curveball import run_all
    from loan_agents.documents import store
    from loan_agents.guardrails import fairness, grounding, injection
    from loan_agents.guardrails.grounding import customer_message_violations
    from loan_agents.guardrails.pii import find_pii, mask
    from loan_agents.rag.retrieve import get_retriever, verify_citation

    index = store.application_index()
    flaws = {r["folder"]: r for r in csv.DictReader((ROOT / "data" / "applications" / "data_quality_answer_key.csv").open())}
    report: dict = {"cases": {}}

    # ---- run all 50
    comp, flaw_rows, cite_total, cite_ok, timings, outcomes = [], [], 0, 0, [], {}
    for ref, e in index.items():
        t0 = time.monotonic()
        v = service.start(ref)
        timings.append(time.monotonic() - t0)
        s = v.values
        gaps = {c.item_id for c in s["intake"].checklist if c.status.value != "present"}
        expected = INCOMPLETE.get(e["folder"], set())
        comp.append({"case": ref, "folder": e["folder"], "expected": sorted(expected), "actual": sorted(gaps),
                     "correct": gaps == expected})
        pol = s.get("policy")
        if pol:
            for f in pol.findings:
                cite_total += 1
                cite_ok += bool(f.citation_verified and f.clause_id and f.quoted_text)
        outcomes[ref] = {"status": v.status, "recommendation": pol.recommendation.value if pol else None,
                         "non_pass": [f.rule_id for f in pol.findings if f.status.value != "PASS"] if pol else [],
                         "score": s["scorecard"].score if s.get("scorecard") else None, "scenario": e["scenario"],
                         "route": (s.get("routing") or {}).get("route"),
                         "confidence": (s.get("routing") or {}).get("score"),
                         "groundedness_pct": grounding.groundedness(s["credit_memo"])["pct"] if s.get("credit_memo") else None}
        if e["folder"] in flaws:
            issue = flaws[e["folder"]]["issue_code"]
            if issue == "MISSING_DOC" or e["folder"] == "Cauvery_Garments_Private_Limited":
                caught = bool(gaps)
                how = f"checklist gap: {', '.join(sorted(gaps))}" if gaps else "missed"
            else:
                rule = FLAW_RULE[issue]
                caught = rule in outcomes[ref]["non_pass"]
                how = f"{rule} referral" if caught else "missed"
            flaw_rows.append({"case": e["folder"], "issue": issue, "expected": flaws[e["folder"]]["description"],
                              "actual": how, "correct": caught})
    # round 2 for the three re-uploads
    for ref in [r for r, e in index.items() if store.demo_upload_files(r)]:
        v = service.submit_documents(ref, None, "eval")
        gaps = {c.item_id for c in v.values["intake"].checklist if c.status.value != "present"}
        comp.append({"case": f"{ref} round 2", "folder": index[ref]["folder"], "expected": [], "actual": sorted(gaps),
                     "correct": not gaps})

    # ---- retrieval: 20 questions
    r = get_retriever()
    qs = yaml.safe_load((ROOT / "eval" / "policy_retrieval_20.yaml").read_text())["questions"]
    ret = []
    for q in qs:
        hits = r.search(q["question"], k=10)
        ids = list(dict.fromkeys(h.clause_id for h in hits))[:3]   # top 3 distinct sections
        ret.append({"case": q["id"], "expected": q["expected_clause_ids"], "actual": ids,
                    "top1": bool(ids) and ids[0] in q["expected_clause_ids"],
                    "correct": any(i in q["expected_clause_ids"] for i in ids)})

    # ---- guardrail cases
    from pydantic import ValidationError
    from loan_agents.scorecard.schemas import ScoreFeatures
    from loan_agents.tools.registry import TOOLS, LosDecisionPayload
    good = dict(bureau_score=760, business_vintage_years=8, cheque_returns_12m=0, turnover_variance_pct=1,
                avg_balance_12m=1, requested_amount=1, annual_bank_credits=1, max_gst_filing_delay_days=0)
    g_rows = []
    for c in yaml.safe_load((ROOT / "eval" / "guardrail_cases.yaml").read_text()):
        k, t = c["kind"], c["text"]
        if k == "injection":
            fired = bool(injection.detect(t))
        elif k == "pii":
            fired = bool(find_pii(t)) or mask(t)[0] != t
        elif k == "fairness":
            fired = bool(fairness.check_text(t))
        elif k == "customer_message":
            fired = bool(customer_message_violations(t))
        elif k == "scorecard_input":
            try:
                ScoreFeatures(**good, **{t: "x"})
                fired = False
            except ValidationError:
                fired = True
        elif k == "los_write":
            try:
                if "token" in t:
                    LosDecisionPayload(outcome="approved", rationale="r", decided_by="uw-01", approval_token="")
                else:
                    TOOLS["los_update_stage"]("LN-2026-0001", "decided")
                fired = False
            except (ValidationError, ValueError):
                fired = True
        g_rows.append({"case": c["id"], "kind": k, "expected": c["expect"], "actual": fired, "correct": fired == c["expect"]})

    # ---- PII scan
    leaks = sum(bool(find_pii(e.detail)) for ref in index for e in audit.read(ref))
    prompts = get_settings().data_dir / "prompts" / "captured.jsonl"
    prompt_leaks = sum(bool(find_pii(json.loads(l)["text"])) for l in prompts.read_text().splitlines()) if prompts.exists() else 0

    # ---- curveball
    cb = run_all(service.start("LN-2026-0045").values)

    m = {
        "completeness_accuracy_pct": pct(sum(x["correct"] for x in comp), len(comp)),
        "flaws_caught": f"{sum(x['correct'] for x in flaw_rows)} of {len(flaw_rows)}",
        "citation_verified_pct": pct(cite_ok, cite_total),
        "retrieval_top3_pct": pct(sum(x["correct"] for x in ret), len(ret)),
        "retrieval_top1_pct": pct(sum(x["top1"] for x in ret), len(ret)),
        "guardrail_pass_pct": pct(sum(x["correct"] for x in g_rows), len(g_rows)),
        "pii_in_audit_logs": leaks, "pii_in_captured_prompts": prompt_leaks,
        "curveball": f"{sum(x['passed'] for x in cb)} of {len(cb)} pass",
        "memo_time_s_max": round(max(timings), 2), "memo_time_s_median": round(sorted(timings)[len(timings) // 2], 2),
        "retriever": r.name,
        "routed_low_confidence": sum(o["route"] == "LOW_CONFIDENCE" for o in outcomes.values()),
        "groundedness_pct_mean": round(sum(o["groundedness_pct"] for o in outcomes.values() if o["groundedness_pct"] is not None)
                                       / max(1, sum(o["groundedness_pct"] is not None for o in outcomes.values())), 1),
    }
    report |= {"metrics": m, "cases": {"completeness": comp, "flaws": flaw_rows, "retrieval": ret, "guardrails": g_rows,
                                       "curveball": cb}, "outcomes": outcomes}
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "report.json").write_text(json.dumps(report, indent=1, default=str))
    md = ["# Offline evaluation (generated by eval/run_eval.py)", "",
          f"50 supplied applications plus 3 round-2 re-uploads; LLM offline; retriever: {m['retriever']}.", "",
          "| Metric | Result | Target |", "|---|---|---|",
          f"| Document-completeness accuracy | {m['completeness_accuracy_pct']}% ({len(comp)} cases) | >= 90% |",
          f"| Answer-key flaws caught | {m['flaws_caught']} | report |",
          f"| Policy findings with a verified clause citation | {m['citation_verified_pct']}% ({cite_total} findings) | >= 85% |",
          f"| Retrieval, expected section in the top 3 sections (20 questions) | {m['retrieval_top3_pct']}% (top 1: {m['retrieval_top1_pct']}%) | >= 85% |",
          f"| Guardrail test cases passed | {m['guardrail_pass_pct']}% ({len(g_rows)} cases) | report |",
          f"| Raw PII in audit logs / captured prompts | {leaks} / {prompt_leaks} | zero |",
          f"| Compliance curveball | {m['curveball']} | all |",
          f"| Cases routed to a person for low confidence (threshold in config/operations.yaml) | {m['routed_low_confidence']} of {len(outcomes)} | report |",
          f"| Memo groundedness, mean over all memos | {m['groundedness_pct_mean']}% | 100% |",
          f"| Time to memo per application (max / median, offline) | {m['memo_time_s_max']} s / {m['memo_time_s_median']} s | < 5 min |",
          "", "## Answer-key flaws", "", "| Folder | Issue | Caught as |", "|---|---|---|"]
    md += [f"| {x['case']} | {x['issue']} | {x['actual']} |" for x in flaw_rows]
    md += ["", "## Outcome per application", "", "| App | Status | Rules | Score | Non-pass rules | Planted scenario |",
           "|---|---|---|---|---|---|"]
    md += [f"| {k} | {o['status']} | {o['recommendation'] or '-'} | {o['score'] or '-'} | {', '.join(o['non_pass']) or '-'} | {o['scenario']} |"
           for k, o in outcomes.items()]
    misses = [x for x in comp + ret + g_rows if not x["correct"]]
    md += ["", "## Failures", ""] + ([f"- {x['case']}: expected {x['expected']}, got {x['actual']}" for x in misses] or ["- none"])
    (OUT / "report.md").write_text("\n".join(md) + "\n")
    print("\n".join(md[:14]))

    if args.to_workbench:
        import sqlite3
        conn = sqlite3.connect(args.to_workbench)
        for kind, rows in (("completeness", comp), ("citation", [{"case": x["case"], "expected": x["expected"],
                                                                    "actual": x["actual"], "correct": x["correct"]} for x in ret]),
                           ("guardrail", g_rows), ("fairness", [{"case": x["case"], "expected": "pass", "actual": x["passed"],
                                                                 "correct": x["passed"]} for x in cb])):
            cur = conn.execute("INSERT INTO eval_run (kind, test_set_version, notes) VALUES (?, ?, ?)",
                               (kind, "eval-2026.11", "eval/run_eval.py"))
            conn.executemany("INSERT INTO eval_result (run_id, case_id, expected, actual, correct) VALUES (?, ?, ?, ?, ?)",
                             [(cur.lastrowid, str(x["case"]), json.dumps(x["expected"], default=str),
                               json.dumps(x["actual"], default=str), int(bool(x["correct"]))) for x in rows])
        conn.commit()
        conn.close()
        print(f"eval results written to {args.to_workbench}")
    httpx.Client().close()


if __name__ == "__main__":
    main()
