"""Persist UC04 allocation decisions and failure notifications before commit."""

from datetime import UTC, datetime
from uuid import uuid4

from psycopg.types.json import Jsonb

from app.components.c10_decision_records.contracts import DecisionRecord
from app.shared.c09_c10_common import AuthContext
from app.shared.result import Failure

from .events import OperationalDisruptionEvent

_FAILURE_KINDS = {
    "insufficient capacity": "capacity_exceeded",
    "ineligible vehicle": "resource_lost",
    "ineligible driver": "driver_unavailable",
    "driver rejected the allocation": "driver_unavailable",
}


class DecisionRejectedError(Exception):
    """Abort the allocation transaction, including its processed-event receipt."""

    def __init__(self, failure: Failure):
        super().__init__(failure.message)
        self.failure = failure


def record_attempt(
    conn, decisions, event, plan, vehicle, allocation_id, problem, existing
):
    now = datetime.now(UTC)
    failure_id = uuid4() if problem else None
    payload = event.payload
    ctx = AuthContext(
        principal_id="service:c08",
        principal_type="Service",
        roles=["Service:C08"],
        correlation_id=event.correlation_id,
    )
    option = str(plan["resource_id"])
    reason = problem or (
        "Existing vehicle commitment remains eligible for the revised plan."
        if existing
        else "Bound vehicle and driver are eligible and capacity is available."
    )
    resources = []
    if vehicle is not None:
        resources.append({"id": vehicle["id"], "version": vehicle["version"]})
    deliveries = []
    if saved := plan["saved_revision"]:
        versions = saved.get("inputVersions", {})
        for need in payload.requirements:
            if version := versions.get(f"delivery:{need.delivery_id}"):
                deliveries.append({"id": need.delivery_id, "version": version})
    # C08 evaluated a binding, not a C09 knowledge query or a negotiation.
    record = DecisionRecord(
        decision_id=uuid4(),
        idempotency_key=f"C08:Allocation:{event.event_id}",
        decision_type="Allocation",
        producer="C08",
        decided_by=ctx.principal_id,
        subject={
            "type": "Allocation",
            "id": allocation_id or failure_id,
            "version": payload.plan_version if allocation_id else None,
        },
        attempt_outcome="Infeasible" if problem else "Selected",
        related_decision_id=payload.decision_id,
        input_versions={
            "deliveries": deliveries,
            "resources": resources,
            "citySnapshotVersion": None,
            "corpusVersion": None,
        },
        selected_option=None
        if problem
        else {
            "optionId": option,
            "summary": reason,
            "details": {
                "planId": str(payload.plan_id),
                "planVersion": payload.plan_version,
                "deliveryId": str(plan["delivery_id"]),
                "requiredKg": payload.requirements[0].capacity.amount,
            },
        },
        considered_alternatives=[
            {
                "optionId": option,
                "summary": "Vehicle bound to the confirmed plan.",
                "rejectedReason": problem,
                "evidenceRefIds": [],
            }
        ]
        if problem
        else [],
        reasons=[
            {"reasonId": "vehicle-commitment", "text": reason, "evidenceRefIds": []}
        ],
        evidence_snapshots=[],
        limitations=["Only the vehicle bound to this delivery was evaluated."],
        run_scope={
            "mode": "Simulation" if event.run_id else "Live",
            "runId": event.run_id,
        },
        decided_at=now,
    )
    # C10 uses psycopg. Borrow the driver connection from the active SQLAlchemy
    # transaction so C10 cannot commit independently of C08.
    driver_conn = conn.connection.driver_connection
    result = decisions.record_decision(driver_conn, ctx, record)
    if isinstance(result, Failure):
        raise DecisionRejectedError(result)
    if problem:
        stage_disruption(
            driver_conn,
            event,
            plan,
            existing,
            problem,
            failure_id,
            result.value.decision_id,
            now,
        )


def stage_disruption(
    conn, event, plan, existing, problem, failure_id, decision_id, now
):
    payload = event.payload
    released = []
    if existing and existing["status"] in {"allocated", "offered", "accepted"}:
        released.append(existing["assignment_ref"])
    disruption = OperationalDisruptionEvent(
        event_id=uuid4(),
        event_type="OperationalDisruption",
        schema_version=1,
        producer="C08",
        observed_at=now,
        emitted_at=now,
        correlation_id=event.correlation_id,
        causation_id=event.event_id,
        scope=event.scope,
        run_id=event.run_id,
        affected={
            "planIds": [payload.plan_id],
            "resourceIds": [plan["resource_id"]],
            "segmentKeys": event.affected.segment_keys,
        },
        entity_versions={str(payload.plan_id): payload.plan_version},
        payload={
            "failureId": failure_id,
            "failureKind": _FAILURE_KINDS.get(problem, "commit_conflict"),
            "planId": payload.plan_id,
            "planVersion": payload.plan_version,
            "deliveryIds": list(
                dict.fromkeys(
                    [
                        plan["delivery_id"],
                        *(r.delivery_id for r in payload.requirements),
                    ]
                )
            ),
            "resourceIds": [plan["resource_id"]],
            "committedState": {"stillCommitted": [], "released": released},
            "decisionId": decision_id,
            "detail": problem,
        },
    )
    conn.execute(
        "INSERT INTO c08_allocation.outbox (event_id, envelope) VALUES (%s, %s)",
        (
            disruption.event_id,
            Jsonb(disruption.model_dump(mode="json", by_alias=True, exclude_none=True)),
        ),
    )
