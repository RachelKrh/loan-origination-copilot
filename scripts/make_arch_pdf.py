"""Generate a one-page agent architecture diagram for the SME Loan Origination Copilot."""
import sys

from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.utils import simpleSplit
from reportlab.pdfgen import canvas

OUT = sys.argv[1] if len(sys.argv) > 1 else "agent_architecture.pdf"
W, H = landscape(A4)

STYLES = {
    "llm":   ("#E8F0FB", "#3B6FB6"),
    "code":  ("#E9F5EC", "#2E7D4F"),
    "human": ("#FFF3DC", "#C27C0E"),
    "ext":   ("#F2F2F2", "#6B6B6B"),
    "orch":  ("#F1ECF9", "#6A4BA8"),
    "note":  ("#FFFFFF", "#9A9A9A"),
}
INK = "#1F2328"
MUTED = "#555B63"

c = canvas.Canvas(OUT, pagesize=(W, H))
c.setTitle("Agent Architecture - SME Loan Origination Copilot")


def box(x, y, w, h, title, lines=(), style="code", tsize=7.6, bsize=6.4, badge=None, dashed=False):
    fill, stroke = STYLES[style]
    c.setFillColor(fill)
    c.setStrokeColor(stroke)
    c.setLineWidth(1.1)
    c.setDash(3, 2) if dashed else c.setDash()
    c.roundRect(x, y, w, h, 5, stroke=1, fill=1)
    c.setDash()
    pad = 5
    ty = y + h - pad - tsize
    tx = x + pad
    if badge is not None:
        c.setFillColor(stroke)
        c.circle(x + pad + 5.5, ty + 2.6, 5.5, stroke=0, fill=1)
        c.setFillColor("#FFFFFF")
        c.setFont("Helvetica-Bold", 7)
        c.drawCentredString(x + pad + 5.5, ty + 0.3, str(badge))
        tx = x + pad + 14
    c.setFillColor(INK)
    c.setFont("Helvetica-Bold", tsize)
    for i, t in enumerate(simpleSplit(title, "Helvetica-Bold", tsize, x + w - pad - tx)):
        c.drawString(tx, ty - i * (tsize + 1.5), t)
        last = ty - i * (tsize + 1.5)
    cy = last - bsize - 3.5
    for ln in lines:
        bold = ln.startswith("→")
        font = "Helvetica-Bold" if bold else "Helvetica"
        c.setFont(font, bsize)
        c.setFillColor(stroke if bold else MUTED)
        for seg in simpleSplit(ln, font, bsize, w - 2 * pad):
            c.drawString(x + pad, cy, seg)
            cy -= bsize + 1.8
    return (x, y, w, h)


def arrow(points, color="#444444", dashed=False, width=1.0, head=True):
    c.setStrokeColor(color)
    c.setFillColor(color)
    c.setLineWidth(width)
    c.setDash(3, 2) if dashed else c.setDash()
    p = c.beginPath()
    p.moveTo(*points[0])
    for pt in points[1:]:
        p.lineTo(*pt)
    c.drawPath(p, stroke=1, fill=0)
    c.setDash()
    if head:
        (x1, y1), (x2, y2) = points[-2], points[-1]
        import math
        a = math.atan2(y2 - y1, x2 - x1)
        L, s = 5.5, 0.45
        hp = c.beginPath()
        hp.moveTo(x2, y2)
        hp.lineTo(x2 - L * math.cos(a - s), y2 - L * math.sin(a - s))
        hp.lineTo(x2 - L * math.cos(a + s), y2 - L * math.sin(a + s))
        hp.close()
        c.drawPath(hp, stroke=0, fill=1)


def label(x, y, text, size=6, color=MUTED, center=False, bold=False, bg=True):
    font = "Helvetica-Bold" if bold else "Helvetica"
    tw = c.stringWidth(text, font, size)
    lx = x - tw / 2 if center else x
    if bg:
        c.setFillColor("#FFFFFF")
        c.rect(lx - 1.5, y - 1.5, tw + 3, size + 2, stroke=0, fill=1)
    c.setFillColor(color)
    c.setFont(font, size)
    c.drawString(lx, y, text)


# --------------------------------------------------------------------------- title
c.setFillColor(INK)
c.setFont("Helvetica-Bold", 15)
c.drawString(30, H - 34, "SME Loan Origination Copilot: Agent Architecture")
c.setFont("Helvetica", 8)
c.setFillColor(MUTED)
c.drawString(30, H - 47, "Northbridge Bank · Group 1 · Working-capital loans up to INR 50 lakh · "
             "one image: workbench :8100 (hosts LangGraph) · mock bank APIs :8000 · policy RAG :8200")

# --------------------------------------------------------------------------- layout
LX, LW = 30, 125            # left column
PX0, PX1 = 172, W - 30      # pipeline span
GAP = 11
N = 7
BW = (PX1 - PX0 - GAP * (N - 1)) / N
PY, PH = 318, 122           # pipeline row

# Inputs + Document Store (left column)
inp = box(LX, 478, LW, 62, "Inputs",
          ["LOS application (mock LOS, 50 apps)", "Dossier: 6 bank stmts, 4 GSTR-3B, 2 ITR, KYC"],
          style="ext")
ds = box(LX, PY, LW, PH, "Document Store",
         ["Extract: PDF text · local OCR · R3 field extractor",
          "PII → tokens (PERSON_1, ADDR_1); acct last-4; GSTIN hashed",
          "Prompt-injection flag", "sha256 per doc, round-tagged",
          "→ StoredDocument[]"],
         style="code")
arrow([(LX + LW / 2, 478), (LX + LW / 2, PY + PH)])

# Orchestrator band
ob = box(PX0, 478, PX1 - PX0, 62, "LangGraph Orchestrator",
         [], style="orch", tsize=8.5)
c.setFont("Helvetica", 6.6)
c.setFillColor(MUTED)
col1 = ["OrchestratorState: application · documents · intake · intelligence · policy · scorecard",
        "credit_memo (+ memo_history) · human_decision · los_result · round",
        "audit_log: append-only AuditEvent (actor, model, prompt_version, in/out hashes)"]
col2 = ["Checkpointer: SQLite (var/checkpoints.sqlite) → interrupt / resume at human gate",
        "Budgets: steps · tool_calls · llm_tokens",
        "Status: RUNNING · AWAITING_APPLICANT · AWAITING_UNDERWRITER",
        "Terminal: WRITTEN_TO_LOS · NEEDS_HUMAN · FAILED"]
for i, t in enumerate(col1):
    c.drawString(PX0 + 8, 478 + 62 - 22 - i * 8.5, t)
for i, t in enumerate(col2):
    c.drawString(PX0 + 318, 478 + 62 - 22 - i * 8.5, t)

# Agent pipeline
specs = [
    ("Intake", ["Classify docs (LLM)", "Checklist vs doc_types.yaml", "Detect blocking gaps",
                "Draft doc request (staff-reviewed)", "→ IntakeResult"], "llm"),
    ("Document Intelligence", ["Bank / GST / ITR metrics computed in code", "Cross-check flags (H/M/L)",
                               "Narrative (LLM)", "→ IntelligenceResult"], "llm"),
    ("Policy", ["Rules code: PASS / FAIL / REFER", "R3 RAG: 412-page manual, §section", "Quote verified in clause + page",
                "→ PolicyResult (ELIGIBLE / REFER / REJECT)"], "llm"),
    ("Risk Scorecard (tool)", ["Scorecard API: 8 numbers only", "No location / protected attrs",
                               "Never a default score", "→ SCORED / UNAVAILABLE"], "code"),
    ("Credit Memo", ["LLM drafts memo", "Every claim cites fact_ids", "Grounding check",
                     "→ VERIFIED / NEEDS_REVIEW"], "llm"),
    ("Underwriter Gate (human)", ["Mandatory; flow pauses", "APPROVE (+conditions)", "REJECT · SEND_BACK",
                                  "RETRY_SCORE", "→ HumanDecision"], "human"),
    ("Action Agent", ["Only LOS writer", "Runs after human decision", "Idempotency-Key",
                      "Read-back verify", "→ LosWriteResult"], "code"),
]
boxes = []
for i, (t, ls, st) in enumerate(specs):
    x = PX0 + i * (BW + GAP)
    boxes.append(box(x, PY, BW, PH, t, ls, style=st, badge=i + 1, tsize=7.4, bsize=6.2))

def cx(b): return b[0] + b[2] / 2

# main flow arrows
arrow([(LX + LW, PY + PH / 2), (PX0, PY + PH / 2)], width=1.3)
for a, b in zip(boxes, boxes[1:]):
    arrow([(a[0] + a[2], PY + PH / 2), (b[0], PY + PH / 2)], width=1.3)

# loop-backs above pipeline
TOP = PY + PH
b1, b4, b6 = boxes[0], boxes[3], boxes[5]
arrow([(cx(b6) + 12, TOP), (cx(b6) + 12, TOP + 27), (cx(b1), TOP + 27), (cx(b1), TOP)],
      color="#C27C0E", dashed=True)
label((cx(b1) + cx(b6)) / 2 + 60, TOP + 24, "SEND_BACK → re-run from Intake (round + 1)",
      color="#C27C0E", center=True, bold=True)
arrow([(cx(b6) - 12, TOP), (cx(b6) - 12, TOP + 13), (cx(b4), TOP + 13), (cx(b4), TOP)],
      color="#C27C0E", dashed=True)
label((cx(b4) + cx(b6)) / 2, TOP + 10, "RETRY_SCORE → Scorecard → Memo",
      color="#C27C0E", center=True, bold=True)

# Applicant loop below Intake
ap = box(b1[0] - 6, 262, BW + 12, 40, "Applicant (via staff)",
         ["AWAITING_APPLICANT", "uploads missing docs"], style="ext", tsize=6.8, bsize=6)
arrow([(cx(b1) - 14, PY), (cx(b1) - 14, 302)], color="#6B6B6B", dashed=True)
arrow([(cx(b1) + 14, 302), (cx(b1) + 14, PY)], color="#6B6B6B", dashed=True)
label(cx(b1) - 13, 308, "gaps", size=5.6, center=True)
label(cx(b1) + 15, 308, "re-upload", size=5.6, center=True)
# Applicant docs flow back into the Document Store
arrow([(b1[0] - 6, 282), (LX + LW / 2, 282), (LX + LW / 2, PY)], color="#6B6B6B", dashed=True)

# Underwriter workbench note under gate
uw = box(b6[0] - 4, 262, BW + 8, 40, "Underwriter workbench",
         ["React workbench (login, roles)", "reads copilot.db projection"], style="human", tsize=6.8, bsize=6)
arrow([(cx(b6), 302), (cx(b6), PY)], color="#C27C0E", dashed=True)

# --------------------------------------------------------------------------- tool layer
TY, TH = 178, 66
tb = box(PX0, TY, PX1 - PX0, TH, "Tool layer (allow-listed; agents never call URLs directly)",
         [], style="code", tsize=7.8)
sw = (PX1 - PX0 - 16 - 2 * 8) / 3
subs = [
    ("tools/enterprise.py", ["bureau_score · core_banking_accounts / kyc",
                             "los_get_application · los_write_decision (APR- token) · los_get_decision"]),
    ("scorecard/client.py · ScorecardClient", ["POST /scorecard/score; 3 attempts, 20 s deadline",
                                               "extra=forbid schema; never a default score"]),
    ("tools/http.py · call()", ["connect/read timeouts + overall deadline; backoff + jitter",
                                "Retry-After; per-service CircuitBreaker; typed CallOutcome"]),
]
for i, (t, ls) in enumerate(subs):
    box(PX0 + 8 + i * (sw + 8), TY + 6, sw, TH - 22, t, ls, style="note", tsize=6.6, bsize=5.9)

# agent → tool-layer calls (dashed), skipping boxes that sit below the pipeline
b2, b3, b7 = boxes[1], boxes[2], boxes[6]
for b, txt in ((b2, "core banking"), (b3, "bureau"), (b4, "score"), (b7, "LOS write")):
    arrow([(cx(b), PY), (cx(b), TY + TH)], color="#2E7D4F", dashed=True)
    label(cx(b), 250, txt, size=5.8, color="#2E7D4F", center=True)

# --------------------------------------------------------------------------- external systems
EY, EH = 104, 54
ext = [
    ("Azure OpenAI + Policy RAG :8200", ["chat: agents 1, 2, 3, 5 (masked text only)", "BM25 or text-embedding-3-small"]),
    ("LOS /los", ["applications · decision write", "Idempotency-Key + approval token"]),
    ("Bureau /bureau", ["score · DPD · delinquencies"]),
    ("Core Banking /core-banking", ["accounts · KYC status"]),
    ("Scorecard /scorecard", ["v3.2 · rules file · reason codes"]),
]
EW = (PX1 - PX0 - 4 * GAP) / 5
eboxes = []
for i, (t, ls) in enumerate(ext):
    eboxes.append(box(PX0 + i * (EW + GAP), EY, EW, EH, t, ls, style="ext", tsize=7.2, bsize=6))
for eb in eboxes[1:]:
    arrow([(cx(eb), TY), (cx(eb), EY + EH)], color="#6B6B6B")
label(PX0 + EW + GAP / 2 + 2, EY + EH + 7, "services/mock_services :8000 · X-API-Key · "
      "fault injection: latency · error · timeout (/admin/faults) · reseeded on start",
      size=5.8, bg=True)

# --------------------------------------------------------------------------- legend (left column)
c.setFont("Helvetica-Bold", 7.5)
c.setFillColor(INK)
c.drawString(LX, 248, "Legend")
items = [("llm", "LLM agent (numbers computed in code)"), ("code", "Deterministic code / tool"),
         ("human", "Human step"), ("ext", "External system / actor"), ("orch", "Orchestration")]
for i, (st, t) in enumerate(items):
    fill, stroke = STYLES[st]
    yy = 232 - i * 15
    c.setFillColor(fill)
    c.setStrokeColor(stroke)
    c.roundRect(LX, yy, 14, 9, 2, stroke=1, fill=1)
    c.setFillColor(MUTED)
    c.setFont("Helvetica", 6.4)
    c.drawString(LX + 19, yy + 2, t)
yy = 232 - 5 * 15
arrow([(LX, yy + 4), (LX + 14, yy + 4)], width=1.3)
c.setFont("Helvetica", 6.4)
c.setFillColor(MUTED)
c.drawString(LX + 19, yy + 2, "Main flow")
arrow([(LX, yy - 11), (LX + 14, yy - 11)], dashed=True)
c.drawString(LX + 19, yy - 13, "Loop-back / tool call")

# --------------------------------------------------------------------------- guardrails footer
FY = 30
c.setFillColor("#FBFBFB")
c.setStrokeColor("#BBBBBB")
c.roundRect(LX, FY, W - 60, 60, 5, stroke=1, fill=1)
c.setFillColor(INK)
c.setFont("Helvetica-Bold", 7.8)
c.drawString(LX + 8, FY + 47, "Guardrails")
rules = [
    "The LLM reasons and writes; rules and the ML scorecard compute eligibility, scores and amounts.",
    "Only the Action agent writes to the LOS, and only after an underwriter decides; writes are idempotent and verified.",
    "No raw PII in any contract: identifiers are tokenised, account numbers last-4, GSTIN hashed.",
    "Scorecard failure yields UNAVAILABLE (never a default score); a file with blocking gaps is never scored.",
    "The system never communicates a credit decision to the customer; applicant requests are document-only and staff-reviewed.",
    "Every step is checkpointed and audit-logged (model, prompt version, input/output hashes).",
]
c.setFont("Helvetica", 6.5)
c.setFillColor(MUTED)
half = (len(rules) + 1) // 2
for i, r in enumerate(rules):
    col, row = divmod(i, half)
    c.drawString(LX + 8 + col * 392, FY + 35 - row * 10, "• " + r)

c.showPage()
c.save()
print("wrote", OUT)
