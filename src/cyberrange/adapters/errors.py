"""Structured adapter errors and the contract's stable error codes (plan §3, §5.2).

Adapter calls never raise for operational problems: every call returns an
:class:`~cyberrange.adapters.model.ExecutionReceipt`, and a problem becomes a receipt
whose ``status`` is not ``succeeded`` and whose ``error`` carries one of these codes.
Inside an adapter, handlers signal problems by raising the exceptions below; the
:class:`~cyberrange.adapters.contract.Adapter` base turns them into receipts.
"""

from __future__ import annotations

from collections.abc import Mapping
from enum import StrEnum
from typing import Any, ClassVar

from cyberrange.domain import CyberRangeError


class ErrorCode(StrEnum):
    """Error codes defined by the contract itself. Adapters add their own (declared in
    their capability manifest's ``error_codes``)."""

    # Refusals: nothing was attempted.
    UNKNOWN_OPERATION = "unknown_operation"
    UNSUPPORTED_OPERATION = "unsupported_operation"
    INVALID_PARAMETERS = "invalid_parameters"
    IDEMPOTENCY_CONFLICT = "idempotency_conflict"
    CONTEXT_EXPIRED = "context_expired"
    CONTEXT_NOT_YET_VALID = "context_not_yet_valid"
    CONTEXT_SITE_MISMATCH = "context_site_mismatch"
    CONTEXT_SCOPE_DENIED = "context_scope_denied"
    CREDENTIAL_REF_MISSING = "credential_ref_missing"
    CONNECTION_REF_MISSING = "connection_ref_missing"
    CONNECTION_TYPE_MISMATCH = "connection_type_mismatch"
    OUTSIDE_CONTEXT = "outside_context"
    RESOURCE_NOT_FOUND = "resource_not_found"
    RESOURCE_CONFLICT = "resource_conflict"
    RESOURCE_IN_USE = "resource_in_use"
    RESOURCE_NOT_READY = "resource_not_ready"
    CAPACITY_EXCEEDED = "capacity_exceeded"
    PLACEMENT_REJECTED = "placement_rejected"
    # Failures: something was attempted.
    PROVIDER_ERROR = "provider_error"
    PROVIDER_UNAVAILABLE = "provider_unavailable"
    PROVIDER_TIMEOUT = "provider_timeout"
    PARTIAL_CREATE = "partial_create"
    CLEANUP_FAILED = "cleanup_failed"
    ADAPTER_INTERNAL_ERROR = "adapter_internal_error"


CONTRACT_ERROR_CODES: frozenset[str] = frozenset(code.value for code in ErrorCode)
"""Codes any adapter may return without declaring them in its manifest."""


class AdapterError(CyberRangeError):
    """Base for errors raised inside adapter handlers.

    ``retryable`` tells the workflow engine whether repeating the call with the same
    idempotency key can help; ``operator_action`` is the plain-language next step when a
    human must intervene (plan §9 "surface a clear operator action").
    """

    default_code: ClassVar[str] = "adapter_error"
    default_retryable: ClassVar[bool] = False

    def __init__(
        self,
        message: str,
        *,
        code: str | None = None,
        details: Mapping[str, Any] | None = None,
        retryable: bool | None = None,
        operator_action: str | None = None,
    ) -> None:
        super().__init__(message, code=str(code) if code is not None else None, details=details)
        self.retryable: bool = type(self).default_retryable if retryable is None else retryable
        self.operator_action: str | None = operator_action


class AdapterRejectedError(AdapterError):
    """The adapter refused the call before doing anything (receipt status ``rejected``)."""

    default_code = "adapter_rejected"


class AdapterFailedError(AdapterError):
    """The call was attempted and failed (receipt status ``failed``). Whatever was created
    before the failure is listed in the receipt."""

    default_code = ErrorCode.PROVIDER_ERROR.value


class AdapterTimeoutError(AdapterError):
    """The provider did not answer in time (receipt status ``timed_out``). The outcome is
    unknown to the caller; provider inventory is the truth."""

    default_code = ErrorCode.PROVIDER_TIMEOUT.value
    default_retryable = True


class ReceiptError(AdapterError):
    """Raised by ``ExecutionReceipt.raise_for_status`` for a receipt that did not succeed."""

    default_code = "adapter_call_failed"
