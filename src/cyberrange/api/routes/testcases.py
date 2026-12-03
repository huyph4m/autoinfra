"""Test-case catalog and stimulus-plan resolution (plan §6, §10.3 steps 1-5).

``POST /testcases/{id}/resolve`` is a *plan preview with explanation*: the resolver chooses
approved adapters from capability manifests and policy, and the answer is a frozen,
explainable plan - or ``needs_authoring`` / ``rejected`` with the reasons. There is no silent
fallback and no override through this API. A resolved plan is stored server-side; creating a
run names it by ``plan_id``, so a run can only execute a plan the resolver produced.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Query, Request

from cyberrange.api import lookups
from cyberrange.api import schemas as m
from cyberrange.api.context import GateDep, IdempotencyKeyDep, not_found, run_idempotent
from cyberrange.api.pagination import ListQueryDep, ListSpec, dict_sorts, paginate
from cyberrange.domain import ConflictError, NotFoundError
from cyberrange.inventory import ReservationState
from cyberrange.policy import Action
from cyberrange.testcases import ResolutionStatus
from cyberrange.testcases import ResolveRequest as ResolverRequest

router = APIRouter(prefix="/testcases", tags=["test cases"])


_SPEC = ListSpec[dict[str, Any]](
    sorts=dict_sorts("id", "title", "scenario_family", "control_class", "safety_class"),
    default_sort="id",
    search=lambda d: (d.get("id"), d.get("title"), d.get("objective"), *d.get("tags", ())),
)


def _summary(revision: Any) -> dict[str, Any]:
    case = revision.test_case
    return {
        "id": case.id,
        "number": revision.number,
        "content_hash": revision.content_hash,
        "title": case.title,
        "objective": case.objective,
        "scenario_family": case.scenario_family,
        "control_class": case.control_class.value,
        "safety_class": case.safety_class.value,
        "tags": list(case.tags),
        "variants": [v.id for v in case.variants],
        "requirements": len(case.requirements),
    }


@router.get("", response_model=m.ItemList, summary="Latest revision of every test case")
def list_test_cases(
    g: GateDep,
    query: ListQueryDep,
    control_class: str | None = None,
    safety_class: str | None = None,
) -> m.ItemList:
    g.require(Action.TESTCASE_VIEW, resource_type="testcase")
    items = [_summary(r) for r in g.s.test_cases.latest()]
    if control_class is not None:
        items = [i for i in items if i["control_class"] == control_class]
    if safety_class is not None:
        items = [i for i in items if i["safety_class"] == safety_class]
    page = paginate(items, query, _SPEC)
    return m.ItemList(items=list(page.items), **page.meta())


@router.get("/{test_case_id}", response_model=dict[str, Any])
def get_test_case(
    test_case_id: str, g: GateDep, version: int | None = Query(default=None, ge=1)
) -> dict[str, Any]:
    g.require(Action.TESTCASE_VIEW, resource_type="testcase", resource_id=test_case_id)
    try:
        revision = g.s.test_cases.get(test_case_id, version)
    except NotFoundError:
        raise not_found("testcase", test_case_id) from None
    return {**_summary(revision), "test_case": revision.test_case.to_data()}


@router.post(
    "/{test_case_id}/resolve",
    response_model=m.ResolutionView,
    summary="Resolve a test case against a reservation's topology: an explained stimulus plan",
)
def resolve_test_case(
    test_case_id: str,
    body: m.ResolveRequest,
    request: Request,
    g: GateDep,
    key: IdempotencyKeyDep,
):
    reservation = lookups.reservation(g, body.reservation_id)
    g.require(
        Action.TESTCASE_RESOLVE,
        resource_type="testcase",
        resource_id=test_case_id,
        reservation=reservation,
    )
    if reservation.state is not ReservationState.HELD:
        raise ConflictError(
            f"reservation {reservation.id} is {reservation.state.value}",
            code="reservation_closed",
        )
    revision_id = reservation.reservation.topology_revision_id
    if revision_id is None:
        raise ConflictError("the reservation has no topology revision", code="no_revision")

    def work() -> m.ResolutionView:
        try:
            g.s.test_cases.get(test_case_id, body.version)
        except NotFoundError:
            raise not_found("testcase", test_case_id) from None
        resolution = g.s.resolver.resolve(
            ResolverRequest(
                test_case_id=test_case_id,
                topology_revision=g.s.revisions.get(revision_id),
                version=body.version,
                variant_id=body.variant_id,
                enforcement_mode=body.enforcement_mode,
                requested_by=g.principal.id,
                site=reservation.site,
            )
        )
        plan_id = None
        if resolution.status is ResolutionStatus.RESOLVED and resolution.plan is not None:
            g.s.api_store.put_stimulus_plan(resolution.plan, reservation_id=reservation.id)
            plan_id = resolution.plan.id
        return m.ResolutionView(
            status=resolution.status.value,  # type: ignore[arg-type]
            plan_id=plan_id,
            plan=resolution.plan.to_data() if resolution.plan is not None else None,
            unmet=[u.to_data() for u in resolution.unmet],
            rejections=[r.to_data() for r in resolution.rejections],
        )

    return run_idempotent(g.s, g.principal, request, key, body, 200, work)
