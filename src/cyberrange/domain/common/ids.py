"""Prefixed entity identifiers and injectable ID factories.

An ID is ``<prefix>_<suffix>`` where the prefix names the entity kind (``run_``, ``res_``,
...) and the suffix is alphanumeric. Library code obtains IDs from an injected
:class:`IdFactory`; tests use :class:`SequentialIdFactory` so runs are reproducible.
"""

from __future__ import annotations

import random
import re
import secrets
import threading
from collections.abc import Callable
from enum import StrEnum
from typing import Annotated, Protocol, runtime_checkable

from pydantic import AfterValidator, StringConstraints

from cyberrange.domain.common.errors import DomainValidationError


class IdPrefix(StrEnum):
    """Registered ID prefixes. Packages use these rather than inventing their own."""

    TOPOLOGY = "top"
    REVISION = "rev"
    RESERVATION = "res"
    RANGE = "rng"
    CHECKPOINT = "chk"
    SNAPSHOT = "snp"
    RUN = "run"
    CORRELATION = "cor"
    LOCK = "lck"
    ALLOCATION = "alc"
    ACCESS_GRANT = "grt"
    ACCESS_SESSION = "ses"
    TUNNEL = "tun"
    APPROVAL = "apr"
    APPROVAL_REQUEST = "apq"
    AUDIT_EVENT = "evt"
    ARTIFACT = "art"
    EVIDENCE_PACKAGE = "pkg"
    SCORECARD = "scr"
    REPORT = "rpt"
    EXECUTION_PLAN = "pln"
    PLAN_STEP = "stp"
    WORKFLOW = "wfl"
    RECEIPT = "rct"
    RESOURCE = "rsc"
    ADAPTER = "adp"
    TEST_CASE = "tcs"
    TEST_CASE_REVISION = "tcr"
    STIMULUS_PLAN = "spl"
    POC = "poc"
    TEARDOWN_RECORD = "tdr"
    OPERATION = "op"
    SCENARIO = "scn"
    INSTANCE = "ins"
    NODE_DEFINITION = "ndf"
    CONNECTION = "con"
    LIBRARY_ENTRY = "lib"
    ASSET = "ast"
    USER = "usr"
    SESSION = "ssn"
    ROLE = "rol"
    VIRTUALIZATION_PLATFORM = "vpl"
    SETTING_CHANGE = "stg"
    IPAM_SUBNET = "sub"
    IPAM_ADDRESS = "ipa"
    IPAM_CONFLICT = "ipc"
    IPAM_SCAN = "isc"


_PREFIX_RE = re.compile(r"^[a-z]{2,6}$")
ENTITY_ID_PATTERN = r"^[a-z]{2,6}_[A-Za-z0-9]{1,64}$"
_ENTITY_ID_RE = re.compile(ENTITY_ID_PATTERN)

EntityId = Annotated[str, StringConstraints(pattern=ENTITY_ID_PATTERN)]
"""Any prefixed ID (``<prefix>_<suffix>``)."""


def _check_prefix_value(prefix: IdPrefix | str) -> str:
    value = str(prefix)
    if not _PREFIX_RE.match(value):
        raise DomainValidationError(
            f"invalid id prefix {value!r}: expected 2-6 lowercase letters",
            code="invalid_id_prefix",
        )
    return value


def is_entity_id(value: str, prefix: IdPrefix | str | None = None) -> bool:
    """True if ``value`` is a well-formed ID (optionally with the given prefix)."""
    if not _ENTITY_ID_RE.match(value):
        return False
    return prefix is None or value.split("_", 1)[0] == str(prefix)


def id_prefix(value: str) -> str:
    """Return the prefix of a well-formed ID; malformed IDs are rejected."""
    if not _ENTITY_ID_RE.match(value):
        raise DomainValidationError(f"malformed id {value!r}", code="malformed_id")
    return value.split("_", 1)[0]


def _prefix_checker(prefix: IdPrefix) -> Callable[[str], str]:
    def check(value: str) -> str:
        if not is_entity_id(value, prefix):
            raise ValueError(f"expected an id of the form '{prefix}_<alphanumeric>'")
        return value

    return check


def prefixed_id(prefix: IdPrefix) -> object:
    """An annotated ``str`` type accepting only IDs with ``prefix`` (for pydantic fields)."""
    return Annotated[str, AfterValidator(_prefix_checker(prefix))]


TopologyId = Annotated[str, AfterValidator(_prefix_checker(IdPrefix.TOPOLOGY))]
RevisionId = Annotated[str, AfterValidator(_prefix_checker(IdPrefix.REVISION))]
ReservationId = Annotated[str, AfterValidator(_prefix_checker(IdPrefix.RESERVATION))]
RunId = Annotated[str, AfterValidator(_prefix_checker(IdPrefix.RUN))]
RangeId = Annotated[str, AfterValidator(_prefix_checker(IdPrefix.RANGE))]
CorrelationId = Annotated[str, AfterValidator(_prefix_checker(IdPrefix.CORRELATION))]
AuditEventId = Annotated[str, AfterValidator(_prefix_checker(IdPrefix.AUDIT_EVENT))]
ApprovalId = Annotated[str, AfterValidator(_prefix_checker(IdPrefix.APPROVAL))]
ScenarioId = Annotated[str, AfterValidator(_prefix_checker(IdPrefix.SCENARIO))]
InstanceId = Annotated[str, AfterValidator(_prefix_checker(IdPrefix.INSTANCE))]
NodeDefinitionId = Annotated[str, AfterValidator(_prefix_checker(IdPrefix.NODE_DEFINITION))]
ConnectionId = Annotated[str, AfterValidator(_prefix_checker(IdPrefix.CONNECTION))]
LibraryEntryId = Annotated[str, AfterValidator(_prefix_checker(IdPrefix.LIBRARY_ENTRY))]
AssetId = Annotated[str, AfterValidator(_prefix_checker(IdPrefix.ASSET))]
UserId = Annotated[str, AfterValidator(_prefix_checker(IdPrefix.USER))]
SessionId = Annotated[str, AfterValidator(_prefix_checker(IdPrefix.SESSION))]
RoleId = Annotated[str, AfterValidator(_prefix_checker(IdPrefix.ROLE))]
VirtualizationPlatformId = Annotated[
    str, AfterValidator(_prefix_checker(IdPrefix.VIRTUALIZATION_PLATFORM))
]
SettingChangeId = Annotated[str, AfterValidator(_prefix_checker(IdPrefix.SETTING_CHANGE))]


@runtime_checkable
class IdFactory(Protocol):
    """Produces new prefixed IDs."""

    def new_id(self, prefix: IdPrefix | str) -> str: ...


class SequentialIdFactory:
    """Deterministic IDs: ``run_000001``, ``run_000002``, ``res_000001`` ... (per prefix).

    Thread-safe. Two factories created the same way produce the same sequence.
    """

    def __init__(self, width: int = 6) -> None:
        if width < 1:
            raise DomainValidationError("width must be >= 1", code="invalid_id_width")
        self._width = width
        self._counters: dict[str, int] = {}
        self._lock = threading.Lock()

    def new_id(self, prefix: IdPrefix | str) -> str:
        value = _check_prefix_value(prefix)
        with self._lock:
            n = self._counters.get(value, 0) + 1
            self._counters[value] = n
        return f"{value}_{n:0{self._width}d}"


class RandomIdFactory:
    """Unpredictable IDs (80 random bits, hex) for production.

    Uses the OS CSPRNG unless an explicit ``random.Random`` is supplied (seeded tests).
    """

    def __init__(self, rng: random.Random | None = None) -> None:
        self._rng = rng
        self._lock = threading.Lock()

    def new_id(self, prefix: IdPrefix | str) -> str:
        value = _check_prefix_value(prefix)
        if self._rng is None:
            suffix = secrets.token_hex(10)
        else:
            with self._lock:
                suffix = f"{self._rng.getrandbits(80):020x}"
        return f"{value}_{suffix}"
