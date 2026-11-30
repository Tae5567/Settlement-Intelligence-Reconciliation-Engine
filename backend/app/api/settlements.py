from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db import get_db
from app.models import LedgerEntry, ProviderTransaction, ReconciliationRun, SettlementBatch
from app.models.settlement import ANY, FeeRule
from app.money import normalize_currency
from app.reconciliation.service import latest_completed_run

router = APIRouter(tags=["settlements"])

FEE_DISCLAIMER = (
    "Fee rules are configuration. The seeded default (1.40% + NGN 50.00, capped at NGN 1,800.00) "
    "is illustrative only and is not any real provider's pricing."
)


# --- fee rules ------------------------------------------------------------------------


class FeeRuleIn(BaseModel):
    merchant_code: str = Field(default=ANY, min_length=1, max_length=50)
    provider_code: str = Field(default=ANY, min_length=1, max_length=50)
    currency: str
    bps: int = Field(ge=0, le=10_000)
    flat_minor: int = Field(default=0, ge=0)
    cap_minor: int | None = Field(default=None, ge=0)
    active: bool = True
    description: str = Field(default="", max_length=300)

    @field_validator("currency")
    @classmethod
    def _currency(cls, v: str) -> str:
        return normalize_currency(v)


class FeeRuleOut(FeeRuleIn):
    model_config = ConfigDict(from_attributes=True)
    id: int
    created_at: datetime


class FeeRulePatch(BaseModel):
    active: bool | None = None
    bps: int | None = Field(default=None, ge=0, le=10_000)
    flat_minor: int | None = Field(default=None, ge=0)
    cap_minor: int | None = Field(default=None, ge=0)
    description: str | None = Field(default=None, max_length=300)


class FeeRuleList(BaseModel):
    disclaimer: str
    rules: list[FeeRuleOut]


@router.get("/fee-rules", response_model=FeeRuleList)
def list_fee_rules(db: Session = Depends(get_db)) -> FeeRuleList:
    rules = db.scalars(select(FeeRule).order_by(FeeRule.id)).all()
    return FeeRuleList(
        disclaimer=FEE_DISCLAIMER, rules=[FeeRuleOut.model_validate(r) for r in rules]
    )


@router.post("/fee-rules", response_model=FeeRuleOut, status_code=status.HTTP_201_CREATED)
def create_fee_rule(body: FeeRuleIn, db: Session = Depends(get_db)) -> FeeRule:
    rule = FeeRule(**body.model_dump())
    db.add(rule)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status_code=409, detail="a rule for this merchant/provider/currency exists"
        ) from exc
    db.refresh(rule)
    return rule


@router.patch("/fee-rules/{rule_id}", response_model=FeeRuleOut)
def update_fee_rule(rule_id: int, body: FeeRulePatch, db: Session = Depends(get_db)) -> FeeRule:
    rule = db.get(FeeRule, rule_id)
    if rule is None:
        raise HTTPException(status_code=404, detail="fee rule not found")
    for key, value in body.model_dump(exclude_unset=True).items():
        setattr(rule, key, value)
    db.commit()
    db.refresh(rule)
    return rule


# --- settlements ----------------------------------------------------------------------


class SettlementBatchOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    settlement_ref: str
    currency: str
    state: str
    expected_gross_minor: int
    expected_fees_minor: int
    expected_refunds_minor: int
    expected_adjustments_minor: int
    expected_net_minor: int
    reported_net_minor: int | None
    received_minor: int | None
    outstanding_minor: int
    settlement_report_id: int | None
    bank_transaction_id: int | None
    run_id: int


class LedgerLineOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    journal: str
    settlement_ref: str | None
    account: str
    direction: str
    amount_minor: int
    currency: str
    memo: str
    source_records: list[dict]


class SettlementDetailOut(BaseModel):
    batch: SettlementBatchOut
    transaction_count: int
    ledger: list[LedgerLineOut]


def _run_or_latest(db: Session, run_id: int | None) -> ReconciliationRun:
    run = db.get(ReconciliationRun, run_id) if run_id else latest_completed_run(db)
    if run is None:
        raise HTTPException(status_code=404, detail="no completed reconciliation run yet")
    return run


@router.get("/settlements", response_model=list[SettlementBatchOut])
def list_settlements(
    run_id: int | None = None, db: Session = Depends(get_db)
) -> list[SettlementBatch]:
    run = _run_or_latest(db, run_id)
    return list(
        db.scalars(
            select(SettlementBatch)
            .where(SettlementBatch.run_id == run.id)
            .order_by(SettlementBatch.settlement_ref)
        )
    )


@router.get("/settlements/outstanding", response_model=list[SettlementBatchOut])
def outstanding_settlements(db: Session = Depends(get_db)) -> list[dict]:
    # Backed by the outstanding_settlements SQL view (migration 0003), so the same
    # definition is available to anyone querying the database directly.
    rows = db.execute(
        text("SELECT * FROM outstanding_settlements ORDER BY settlement_ref")
    ).mappings()
    return [dict(r) for r in rows]


@router.get("/settlements/{settlement_ref}", response_model=SettlementDetailOut)
def settlement_detail(
    settlement_ref: str, run_id: int | None = None, db: Session = Depends(get_db)
) -> SettlementDetailOut:
    run = _run_or_latest(db, run_id)
    batch = db.scalar(
        select(SettlementBatch).where(
            SettlementBatch.run_id == run.id, SettlementBatch.settlement_ref == settlement_ref
        )
    )
    if batch is None:
        raise HTTPException(status_code=404, detail="settlement batch not found in this run")
    count = db.scalar(
        select(func.count())
        .select_from(ProviderTransaction)
        .where(ProviderTransaction.settlement_ref == settlement_ref)
    )
    ledger = db.scalars(
        select(LedgerEntry)
        .where(LedgerEntry.run_id == run.id, LedgerEntry.settlement_ref == settlement_ref)
        .order_by(LedgerEntry.id)
    ).all()
    return SettlementDetailOut(
        batch=SettlementBatchOut.model_validate(batch),
        transaction_count=count or 0,
        ledger=[LedgerLineOut.model_validate(line) for line in ledger],
    )


class AccountBalance(BaseModel):
    account: str
    currency: str
    debit_minor: int
    credit_minor: int
    balance_minor: int  # debit - credit


class LedgerOut(BaseModel):
    run_id: int
    balanced: bool
    accounts: list[AccountBalance]


@router.get("/ledger", response_model=LedgerOut)
def ledger_summary(run_id: int | None = None, db: Session = Depends(get_db)) -> LedgerOut:
    run = _run_or_latest(db, run_id)
    debit = func.coalesce(
        func.sum(LedgerEntry.amount_minor).filter(LedgerEntry.direction == "debit"), 0
    )
    credit = func.coalesce(
        func.sum(LedgerEntry.amount_minor).filter(LedgerEntry.direction == "credit"), 0
    )
    rows = db.execute(
        select(LedgerEntry.account, LedgerEntry.currency, debit, credit)
        .where(LedgerEntry.run_id == run.id)
        .group_by(LedgerEntry.account, LedgerEntry.currency)
        .order_by(LedgerEntry.account)
    ).all()
    accounts = [
        AccountBalance(account=a, currency=c, debit_minor=d, credit_minor=cr, balance_minor=d - cr)
        for a, c, d, cr in rows
    ]
    return LedgerOut(
        run_id=run.id,
        balanced=sum(a.debit_minor for a in accounts) == sum(a.credit_minor for a in accounts),
        accounts=accounts,
    )
