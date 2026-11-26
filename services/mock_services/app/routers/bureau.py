"""Mock credit bureau. Looks up by tokenised customer_id, never by PAN."""
from fastapi import APIRouter, Depends, HTTPException

from .. import db
from ..security import fault_dependency, require_api_key

router = APIRouter(
    prefix="/bureau",
    tags=["Credit bureau"],
    dependencies=[Depends(require_api_key), Depends(fault_dependency("bureau"))],
)


@router.get("/scores/{customer_id}")
def get_score(customer_id: str):
    with db.tx() as c:
        row = c.execute("SELECT * FROM bureau_reports WHERE customer_id = ?", (customer_id,)).fetchone()
        if row is None:
            raise HTTPException(404, f"No bureau record for {customer_id}")
        return dict(row)
