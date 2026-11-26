"""Mock core banking lookup. Accounts are identified by tokens, never by real account numbers."""
from datetime import date

from fastapi import APIRouter, Depends, HTTPException

from .. import db
from ..security import fault_dependency, require_api_key

router = APIRouter(
    prefix="/core-banking",
    tags=["Core banking"],
    dependencies=[Depends(require_api_key), Depends(fault_dependency("core_banking"))],
)


def _customer(c, customer_id: str):
    row = c.execute("SELECT * FROM customers WHERE customer_id = ?", (customer_id,)).fetchone()
    if row is None:
        raise HTTPException(404, f"Unknown customer {customer_id}")
    return row


@router.get("/customers/{customer_id}/accounts")
def get_accounts(customer_id: str):
    with db.tx() as c:
        cust = _customer(c, customer_id)
        accounts = [dict(r) for r in c.execute(
            "SELECT account_token, account_type, opened_date, status, current_balance, avg_balance_6m, avg_balance_12m "
            "FROM accounts WHERE customer_id = ? ORDER BY opened_date", (customer_id,))]
        since = accounts[0]["opened_date"] if accounts else None
        years = round((date.today() - date.fromisoformat(since)).days / 365.25, 1) if since else None
        return {
            "customer_id": customer_id,
            "business_name": cust["business_name"],
            "relationship_since": since,
            "relationship_years": years,
            "accounts": accounts,
        }


@router.get("/customers/{customer_id}/kyc")
def get_kyc(customer_id: str):
    with db.tx() as c:
        _customer(c, customer_id)
        row = c.execute("SELECT * FROM kyc WHERE customer_id = ?", (customer_id,)).fetchone()
        return dict(row)
