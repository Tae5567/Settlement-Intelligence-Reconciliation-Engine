"""Domain vocabularies. Stored as VARCHAR with CHECK constraints (see common.py)."""

from enum import StrEnum


class Source(StrEnum):
    PROVIDER = "provider"
    MERCHANT = "merchant"
    SETTLEMENT = "settlement"
    BANK = "bank"


class ProviderKind(StrEnum):
    PAYMENT = "payment"
    REFUND = "refund"
    REVERSAL = "reversal"


class ProviderStatus(StrEnum):
    SUCCESS = "success"
    FAILED = "failed"
    REVERSED = "reversed"


class MerchantKind(StrEnum):
    PAYMENT = "payment"
    REFUND = "refund"


class MerchantStatus(StrEnum):
    PAID = "paid"
    PENDING = "pending"
    FAILED = "failed"
    REFUNDED = "refunded"


class SettlementStatus(StrEnum):
    SUCCESS = "success"
    PENDING = "pending"
    FAILED = "failed"
