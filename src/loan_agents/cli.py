"""`loan` command line: drive applications end to end against the mock bank APIs and the policy RAG.

The workbench (browser) is the main demo; this CLI is the backup demo and the operator's tool.
    loan list                          the 50 applications and their planted scenarios
    loan run LN-2026-0018              run the copilot (stops at a human step)
    loan show LN-2026-0018 [--memo]    current state
    loan trace LN-2026-0018            output of every stage
    loan upload LN-2026-0024           submit the prepared re-upload (or --file ...)
    loan decide LN-2026-0018 --decision APPROVE --user uw-01 --password demo123
    loan fault scorecard 503 | clear   inject a mock API fault
    loan curveball LN-2026-0045        compliance curveball proof (3 cases)
    loan check-policy                  every rule's clause resolves in the policy index
"""
from __future__ import annotations

import json

import httpx
import typer

from loan_agents import service
from loan_agents.audit import logger as audit
from loan_agents.common.fmt import inr, num
from loan_agents.documents import store

app = typer.Typer(add_completion=False, no_args_is_help=True)


def _down(e: Exception) -> None:
    typer.secho(f"A service is not reachable ({type(e).__name__}). Start them with `make up` or `make dev`.",
                fg="red", err=True)
    raise typer.Exit(2)


def _sync():
    """Keep the workbench screens current when the CLI drives a case (same copilot.db as the browser)."""
    from loan_agents import workbench_sync
    if not workbench_sync.db_path().exists():
        return None
    return workbench_sync.project


def _print(v: service.View, memo: bool = False) -> None:
    s = v.values
    typer.secho(f"{v.application_ref}: {v.status} ({v.status_reason})", bold=True)
    if v.waiting_for:
        typer.echo(f"  waiting for: {v.waiting_for}")
    if it := s.get("intake"):
        gaps = [f"{c.item_id} ({c.detail})" for c in it.checklist if c.status.value != "present"]
        typer.echo(f"  intake: {len(it.classifications)} documents; gaps: {', '.join(gaps) or 'none'}")
    if intel := s.get("intelligence"):
        m = intel.metrics
        typer.echo(f"  bank credits {inr(m.bank_credits_total)} ({m.bank_months_covered} months), GST FY {inr(m.gst_turnover_fy)}, "
                   f"GST vs bank {num(m.gst_vs_bank_q4_pct)}%, ITR vs GST {num(m.itr_vs_gst_pct)}%, vintage {num(m.vintage_years)}y")
        for f in intel.flags:
            typer.echo(f"  flag {f.severity.value}: {f.rule} - {f.detail}")
    if p := s.get("policy"):
        typer.echo(f"  policy: {p.recommendation.value} (retriever {p.retriever})")
        for f in p.findings:
            if f.status.value != "PASS":
                typer.echo(f"    {f.rule_id} {f.status.value}: {num(f.actual)} vs {num(f.threshold)} "
                           f"§{f.clause_id} p.{f.page} verified={f.citation_verified}")
    if sc := s.get("scorecard"):
        typer.echo(f"  score: {sc.score} {sc.risk_band}" if sc.status == "SCORED"
                   else f"  score: UNAVAILABLE ({sc.error.type.value}: {sc.error.message[:80]})")
    if m := s.get("credit_memo"):
        typer.echo(f"  memo v{m.version}: {m.status}")
        if memo:
            from loan_agents.agents.memo import build_facts, to_markdown
            typer.echo(to_markdown(m, build_facts(s)))
    if lr := s.get("los_result"):
        typer.echo(f"  LOS: {lr.status} verified={lr.verified} {lr.error or ''}")


@app.command("list")
def list_apps():
    for ref, e in store.application_index().items():
        typer.echo(f"{ref}  {e['business_name'][:40]:40}  {e['scenario']}")


@app.command()
def run(ref: str):
    try:
        if (cb := _sync()) is not None:
            from loan_agents import workbench_sync
            workbench_sync.reset_application(ref)
        _print(service.start(ref, on_update=cb))
    except httpx.HTTPError as e:
        _down(e)


@app.command()
def show(ref: str, memo: bool = typer.Option(False, "--memo"), request: bool = typer.Option(False, "--request")):
    v = service.view(ref)
    if not v.exists:
        raise typer.BadParameter(f"{ref} has not been run")
    _print(v, memo)
    if request and v.values.get("intake"):
        typer.echo(v.values["intake"].applicant_request_draft or "(no request)")


@app.command()
def trace(ref: str, stage: str = typer.Option(None, "--stage")):
    for r in service.trace(ref):
        if stage and r.node != stage:
            continue
        typer.secho(f"{r.index}. {r.label} (round {r.round or 1})" + (" - waiting" if r.pending else
                    f" {r.latency_ms} ms"), bold=True)
        if it := r.outputs.get("intake"):
            for c in it.classifications:
                typer.echo(f"   {c.doc_id} -> {c.doc_type} {c.method} conf {c.confidence} {c.reasoning}")
        for k, v in r.outputs.items():
            if k not in ("intake", "documents", "audit_log"):
                typer.echo(f"   {k}: {str(v)[:160]}")


@app.command()
def upload(ref: str, file: list[str] = typer.Option(None, "--file")):
    _print(service.submit_documents(ref, file or None, "analyst-01", on_update=_sync()))


@app.command()
def decide(ref: str, decision: str = typer.Option(...), user: str = typer.Option(...), password: str = typer.Option(...),
           amount: float = typer.Option(None), condition: list[str] = typer.Option(None),
           reason: list[str] = typer.Option(None, "--reason", help="rule id, e.g. R-AMT-01"),
           justification: str = typer.Option("")):
    try:
        v = service.decide(ref, user, password, decision.upper(), approved_amount=amount, conditions=condition or [],
                           justification=justification, reason_codes=reason or [], on_update=_sync())
    except service.AuthError as e:
        typer.secho(f"denied: {e}", fg="red")
        raise typer.Exit(1)
    _print(v)


@app.command("retry-write")
def retry_write(ref: str):
    _print(service.retry_write(ref, on_update=_sync()))


@app.command()
def fault(service_name: str = typer.Argument(..., metavar="SERVICE", help="los | bureau | core_banking | scorecard"),
          spec: str = typer.Argument(..., help="clear | 500 | 503 | timeout | latency:3000")):
    from loan_agents.tools import enterprise
    try:
        typer.echo(json.dumps(enterprise.set_fault(service_name, spec)))
    except httpx.HTTPError as e:
        _down(e)


@app.command()
def audit_log(ref: str):
    for e in audit.read(ref):
        typer.echo(f"{e.ts:%H:%M:%S} {e.actor:12} {e.step:28} {e.status:8} {e.model or '':18} {e.detail[:110]}")


@app.command()
def curveball(ref: str = typer.Argument("LN-2026-0045")):
    from loan_agents.curveball import run_all
    v = service.view(ref)
    if not v.exists or "policy" not in v.values:
        v = service.start(ref)
    for r in run_all(v.values):
        typer.secho(f"{r['case']}: {'PASS' if r['passed'] else 'FAIL'}", fg="green" if r["passed"] else "red")
        typer.echo("   " + json.dumps({k: v for k, v in r.items() if k not in ("case", "passed")}, default=str)[:400])


@app.command("check-policy")
def check_policy():
    """Every rule's clause resolves in the policy index, and the quoted sentence is found in it."""
    from loan_agents.agents.policy import best_sentence
    from loan_agents.rag.retrieve import get_retriever, verify_citation
    from loan_agents.tools.rules import load_rules
    r = get_retriever()
    try:
        typer.echo(f"policy RAG: {r.health()}")
    except Exception as e:  # noqa: BLE001
        _down(e)
    bad = 0
    for rule in load_rules()["rules"]:
        hits = r.search(f"{rule.get('query', '')} {rule['description']}", k=1, clause_id=rule["clause_id"])
        quote = best_sentence(hits[0].text, rule.get("query", "") + " " + rule["description"]) if hits else None
        ok, chunk = verify_citation(r, rule["clause_id"], quote)
        bad += not ok
        typer.echo(f"{'OK ' if ok else 'BAD'} {rule['rule_id']:10} §{rule['clause_id']:6} "
                   f"{(chunk.section_title if chunk else '-')[:40]:40} p.{chunk.page if chunk else '-'}")
    raise typer.Exit(1 if bad else 0)


@app.command()
def traces(ref: str = typer.Argument(None, help="application id, e.g. LN-2026-0018; omit for the latest run"),
           runs: int = typer.Option(1, "--runs", "-n", help="how many recent runs to show")):
    """Show the trace of each recent run: every step, its duration, and its status.

    The same data is in Jaeger (http://localhost:16686) when the stack is running."""
    from loan_agents.observability import read_spans
    spans = read_spans()
    if not spans:
        typer.echo("No traces yet. Run an application first (for example: loan run LN-2026-0018).")
        raise typer.Exit()
    roots = [s for s in spans if s["name"] == "copilot.run"]
    if ref:
        roots = [s for s in roots if s["attributes"].get("application_ref") == ref]
    for root in roots[-runs:]:
        group = [s for s in spans if s["trace_id"] == root["trace_id"]]
        ref_text = root["attributes"].get("application_ref", "?")
        total = root["duration_ms"]
        typer.secho(f"\n{ref_text}  trace {root['trace_id'][:12]}…  total {total:.0f} ms", bold=True)
        _print_tree(group, root["span_id"], depth=0)


def _print_tree(group: list[dict], parent_id: str, depth: int) -> None:
    children = sorted((s for s in group if s["parent_id"] == parent_id), key=lambda s: s["start"])
    for c in children:
        if c["name"].startswith(("fastapi.", "GET ", "POST ", "PUT ", "PATCH ")):
            continue
        mark = {"error": "✗", "ok": "✓"}.get(c["status"], " ")
        extra = ""
        a = c["attributes"]
        if "model" in a:
            extra = f"  model={a['model']} prompt={a.get('prompt_version', '')}"
        elif "ok" in a:
            extra = f"  ok={a['ok']}"
        typer.echo(f"  {'  ' * depth}{mark} {c['name']:<32} {c['duration_ms']:>8.1f} ms{extra}")
        _print_tree(group, c["span_id"], depth + 1)


if __name__ == "__main__":
    app()
