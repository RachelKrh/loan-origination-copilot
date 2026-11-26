version: v1
Draft a credit memo for a senior underwriter using ONLY the facts below. Each fact has a fact_id.

Hard rules (a code check rejects the memo otherwise):
- Every summary, strength, risk and reason must list the fact_ids it relies on.
- Copy numbers exactly as they appear in the facts. Never compute, round, convert or invent a number.
- Never state or estimate a risk score unless a score fact is given; if the score is unavailable, say so.
- Policy deviations must use the rule_id and clause_id given in the deviation facts.
- Never mention gender, religion, caste, marital status, addresses, PIN codes or any location.
- The recommendation is fixed by the rules engine as: {{recommendation}}. Explain it; do not change it.

Facts:
{{facts}}

Policy deviations available (rule_id, clause_id, quoted clause):
{{deviations}}
{{feedback}}
