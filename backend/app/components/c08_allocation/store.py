"""PostgreSQL transactions for the single-vehicle, run-scoped PlanReady slice."""

import json
from contextlib import contextmanager
from datetime import UTC, datetime
from decimal import Decimal

import psycopg
from sqlalchemy import select, text
from sqlalchemy.exc import SQLAlchemyError

from app.components.c05_planning.allocation import (
    check_current_version,
    get_delivery_route,
)
from app.components.c08_allocation.decisions import record_attempt
from app.components.c08_allocation.revisions import matches_event, route_fits
from app.components.c10_decision_records.postgres_store import PostgresDecisionStore
from app.components.c10_decision_records.service import DecisionRecords
from app.components.resources.service import ResourceService
from app.infrastructure.database import resources
from app.infrastructure.errors import APIError
from app.shared.contracts import RunScopeSelector
from app.shared.outbox import OutboxUnavailableError, PostgresOutboxBatch
from app.shared.result import Failure


def conflict(message):
    return APIError(409, "CONFLICT", message)


def lock_key(conn, value):
    conn.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:value, 0))"),
        {"value": value},
    )


def has_driver_membership(conn, provider, driver):
    # Hold a matching grant until the binding or allocation transaction commits.
    return (
        conn.execute(
            text("""
            SELECT 1 FROM c02_identity_access.provider_memberships
            WHERE provider_id=:provider AND principal_id=:driver AND role='driver'
            FOR SHARE
        """),
            {"provider": provider, "driver": driver},
        ).scalar()
        is not None
    )


class AllocationStore:
    def __init__(self, engine, freshness_seconds):
        self.engine = engine
        self.resources = ResourceService(engine, freshness_seconds)
        self.decisions = DecisionRecords(
            PostgresDecisionStore(), lambda: datetime.now(UTC)
        )

    @contextmanager
    def outbox_batch(self, limit):
        try:
            with self.engine.begin() as conn:
                yield PostgresOutboxBatch(
                    conn.connection.driver_connection, "c08_allocation", limit
                )
        except (psycopg.Error, SQLAlchemyError) as error:
            raise OutboxUnavailableError(
                "C08 disruption outbox is unavailable"
            ) from error

    def vehicle(self, conn, provider, resource):
        conn.execute(
            text("SELECT set_config('app.provider_id', :provider, true)"),
            {"provider": str(provider)},
        )
        row = (
            conn.execute(
                select(resources)
                .where(resources.c.provider_id == provider, resources.c.id == resource)
                .with_for_update(read=True)
            )
            .mappings()
            .first()
        )
        if (
            row
            and row["resource_type"] == "vehicle"
            and self.resources.present(row)["planning_eligible"]
        ):
            return row
        return None

    def consume(self, event):
        payload = event.payload
        with self.engine.begin() as conn:
            plan = (
                conn.execute(
                    text("""
                SELECT * FROM c08_allocation.demo_plans WHERE plan_id=:plan
                AND run_id IS NOT DISTINCT FROM :run FOR SHARE
            """),
                    {"plan": payload.plan_id, "run": event.run_id},
                )
                .mappings()
                .first()
            )
            if not plan:
                return "outside configured demo"
            # Lock before inspecting the existing commitment. An operator or driver
            # may be changing its state while this event is being delivered.
            lock_key(conn, f"c08:capacity:{event.run_id}:{plan['resource_id']}")
            existing = (
                conn.execute(
                    text("""
                    SELECT * FROM c08_allocation.allocations
                    WHERE run_id IS NOT DISTINCT FROM :run_id AND plan_id=:plan_id
                      AND delivery_id=:delivery_id FOR UPDATE
                """),
                    plan,
                )
                .mappings()
                .first()
            )
            if plan["plan_version"] is None:
                scope = RunScopeSelector(scope=event.scope, run_id=event.run_id)
                # Look up a delivery in the event. If a revision replaced the bound
                # delivery, the saved requirements let us retire its old commitment.
                route = get_delivery_route(
                    conn,
                    scope,
                    payload.plan_id,
                    payload.plan_version,
                    payload.requirements[0].delivery_id,
                )
                if isinstance(route, Failure):
                    if (
                        route.kind == "Unavailable"
                        or route.message == "C05.CONFIRMED_VERSION_NOT_FOUND"
                    ):
                        return "plan unavailable"
                    return "invalid saved delivery route"
                current = check_current_version(
                    conn, scope, payload.plan_id, payload.plan_version
                )
                if isinstance(current, Failure):
                    return (
                        "superseded"
                        if current.kind == "Conflict"
                        else "plan unavailable"
                    )
                # C05 now holds its shared plan lock through the allocation commit.
                plan = {
                    **plan,
                    "plan_version": route.value.plan.version,
                    "saved_revision": route.value.plan.model_dump(
                        mode="json", by_alias=True, exclude_none=True
                    ),
                    "departure_at": route.value.planned_departure_at,
                }
            if payload.plan_version > plan["plan_version"]:
                return "plan unavailable"
            saved = plan["saved_revision"]
            if (
                existing
                and existing["plan_version"] < payload.plan_version
                and payload.plan_version == plan["plan_version"]
                and saved is None
            ):
                return "plan unavailable"

            seen = conn.execute(
                text("""
                INSERT INTO c08_allocation.processed_events VALUES (:event,:correlation)
                ON CONFLICT DO NOTHING RETURNING event_id
            """),
                {"event": event.event_id, "correlation": event.correlation_id},
            ).scalar()
            if not seen:
                return "duplicate"
            if payload.plan_version < plan["plan_version"]:
                return "superseded"
            if saved and not matches_event(saved, event):
                return "event differs from saved plan"
            if existing and existing["plan_version"] >= payload.plan_version:
                return "already committed"

            needs = payload.requirements
            vehicle = self.vehicle(conn, plan["provider_id"], plan["resource_id"])
            problem = self.commitment_problem(conn, plan, needs, vehicle, existing)
            if existing:
                status = existing["status"]
                if not problem and status == "rejected":
                    problem = "driver rejected the allocation"
                if not problem and status == "unresolved":
                    problem = "previous commitment unresolved"
                if problem:
                    status = "unresolved"
                conn.execute(
                    text("""
                        UPDATE c08_allocation.allocations
                        SET plan_version=:version, event_id=:event,
                            correlation_id=:trace, resource_version=:resource_version,
                            status=:status
                        WHERE allocation_id=:id
                    """),
                    {
                        "version": payload.plan_version,
                        "event": event.event_id,
                        "trace": event.correlation_id,
                        "id": existing["allocation_id"],
                        "resource_version": vehicle["version"]
                        if vehicle
                        else existing["resource_version"],
                        "status": status,
                    },
                )
                allocation_id = existing["allocation_id"]
                outcome = "unresolved" if problem else "carried forward"
            elif problem:
                allocation_id = None
                outcome = problem
            else:
                kg = Decimal(str(needs[0].capacity.amount))
                allocation_id = conn.execute(
                    text("""
                    INSERT INTO c08_allocation.allocations
                        (run_id,event_id,correlation_id,plan_id,plan_version,delivery_id,
                         provider_id,resource_id,resource_name,resource_version,
                         driver_id,capacity_kg)
                    VALUES (:run_id,:event,:correlation,:plan_id,:plan_version,
                            :delivery_id,:provider_id,:resource_id,:name,:version,
                            :driver_id,:kg)
                    ON CONFLICT (run_id,plan_id,delivery_id) DO NOTHING
                    RETURNING allocation_id
                """),
                    {
                        **plan,
                        "event": event.event_id,
                        "correlation": event.correlation_id,
                        "name": vehicle["name"],
                        "version": vehicle["version"],
                        "kg": kg,
                    },
                ).scalar()
                if allocation_id is None:
                    return "already committed"
                outcome = "allocated"
            record_attempt(
                conn,
                self.decisions,
                event,
                plan,
                vehicle,
                allocation_id,
                problem,
                existing,
            )
            return outcome

    def commitment_problem(self, conn, plan, needs, vehicle, existing):
        if len(needs) != 1:
            return "unsupported requirements"
        need = needs[0]
        kg = Decimal(str(need.capacity.amount))
        if (
            need.delivery_id != plan["delivery_id"]
            or need.capacity.unit != "kg"
            or (plan["required_kg"] is not None and kg != plan["required_kg"])
        ):
            return "unsupported requirements"
        if not vehicle or vehicle["details"]["vehicle_category"] != need.resource_kind:
            return "ineligible vehicle"
        if not has_driver_membership(conn, plan["provider_id"], plan["driver_id"]):
            return "ineligible driver"
        if existing and (
            existing["capacity_kg"] != kg
            or existing["resource_id"] != vehicle["id"]
            or existing["driver_id"] != plan["driver_id"]
            or existing["provider_id"] != plan["provider_id"]
        ):
            return "changed commitment"
        if plan["saved_revision"] and not route_fits(
            plan["saved_revision"],
            need.delivery_id,
            vehicle["details"],
            plan["departure_at"],
        ):
            return "incompatible route"
        used = conn.execute(
            text("""
            SELECT coalesce(sum(capacity_kg),0) FROM c08_allocation.allocations
            WHERE resource_id=:resource AND run_id IS NOT DISTINCT FROM :run
              AND status IN ('allocated','offered','accepted')
              AND allocation_id IS DISTINCT FROM :own
        """),
            {
                "resource": vehicle["id"],
                "run": plan["run_id"],
                "own": existing["allocation_id"] if existing else None,
            },
        ).scalar_one()
        if used + kg > Decimal(str(vehicle["details"]["max_weight_kg"])):
            return "insufficient capacity"
        return None

    def assignments(self, ctx, operator, run_id):
        with self.engine.connect() as conn:
            return (
                conn.execute(
                    text("""
                SELECT plan_id, plan_version, delivery_id, assignment_ref,
                       resource_name, resource_id, offer_id, driver_id,
                       status, correlation_id
                FROM c08_allocation.allocations WHERE provider_id=:provider
                  AND run_id IS NOT DISTINCT FROM :run
                  AND (:operator OR (driver_id=:actor AND offer_id IS NOT NULL))
                ORDER BY plan_id, delivery_id
            """),
                    {
                        "provider": ctx.acting_provider_id,
                        "actor": ctx.principal_id,
                        "operator": operator,
                        "run": run_id,
                    },
                )
                .mappings()
                .all()
            )

    def command(self, ctx, run_id, key, operation, command, apply):
        receipt = {
            "provider": ctx.acting_provider_id,
            "actor": ctx.principal_id,
            "operation": operation,
            "run": run_id,
            "key": key,
        }
        with self.engine.begin() as conn:
            lock_key(
                conn,
                f"c08:command:{ctx.acting_provider_id}:{ctx.principal_id}:{operation}:{key}",
            )
            previous = (
                conn.execute(
                    text("""
                SELECT command, outcome FROM c08_allocation.command_receipts
                WHERE (provider_id, principal_id, operation, key)
                    = (:provider, :actor, :operation, :key)
                  AND run_id IS NOT DISTINCT FROM :run
            """),
                    receipt,
                )
                .mappings()
                .first()
            )
            if previous:
                if previous["command"] != command:
                    raise conflict(
                        "Idempotency key already used for a different command."
                    )
                return previous["outcome"]
            outcome = apply(conn)
            conn.execute(
                text("""
                INSERT INTO c08_allocation.command_receipts
                (provider_id, principal_id, operation, key, command, outcome, run_id)
                VALUES (:provider, :actor, :operation, :key,
                 CAST(:command AS jsonb), CAST(:outcome AS jsonb), :run)
            """),
                {
                    **receipt,
                    "command": json.dumps(command),
                    "outcome": json.dumps(outcome),
                },
            )
            return outcome

    def check_current(self, conn, row):
        binding = conn.execute(
            text("""
            SELECT plan_version FROM c08_allocation.demo_plans
            WHERE plan_id=:plan AND run_id IS NOT DISTINCT FROM :run FOR SHARE
        """),
            {"plan": row["plan_id"], "run": row["run_id"]},
        ).one_or_none()
        if binding is None:
            raise conflict("The allocation's plan binding is missing.")
        version = binding.plan_version
        if version is None:
            scope = RunScopeSelector(
                scope="simulation" if row["run_id"] else "live", run_id=row["run_id"]
            )
            current = check_current_version(
                conn, scope, row["plan_id"], row["plan_version"]
            )
            if isinstance(current, Failure):
                if current.kind == "Unavailable":
                    raise APIError(
                        503, "UNAVAILABLE", "Cannot verify the current plan version."
                    )
                raise conflict("The saved plan has changed.")
        vehicle = self.vehicle(conn, row["provider_id"], row["resource_id"])
        if (
            (version is not None and version != row["plan_version"])
            or not vehicle
            or vehicle["version"] != row["resource_version"]
        ):
            raise conflict("The saved plan or vehicle has changed.")

    def offer(self, ctx, body, key, run_id):
        def apply(conn):
            row = (
                conn.execute(
                    text("""
                SELECT * FROM c08_allocation.allocations
                WHERE plan_id=:plan AND delivery_id=:delivery
                AND provider_id=:provider AND run_id IS NOT DISTINCT FROM :run
                FOR UPDATE
            """),
                    {
                        "plan": body.plan_id,
                        "delivery": body.delivery_id,
                        "run": run_id,
                        "provider": ctx.acting_provider_id,
                    },
                )
                .mappings()
                .first()
            )
            if not row or row["plan_version"] != body.expected_version:
                raise conflict(
                    "No current allocation for this delivery and plan version."
                )
            if row["status"] not in ("allocated", "offered"):
                raise conflict("This assignment already has a final response.")
            self.check_current(conn, row)
            if row["status"] == "allocated":
                conn.execute(
                    text("""
                    UPDATE c08_allocation.allocations
                    SET status='offered', offer_id=gen_random_uuid()
                    WHERE assignment_ref=:ref
                """),
                    {"ref": row["assignment_ref"]},
                )
            return outcome(row, "awaiting_acceptance", "awaiting_uc04_acceptance")

        return self.command(
            ctx,
            run_id,
            key,
            "assign",
            body.model_dump(mode="json", by_alias=True),
            apply,
        )

    def respond(self, ctx, offer, response, key, run_id):
        def apply(conn):
            row = (
                conn.execute(
                    text("""
                SELECT * FROM c08_allocation.allocations
                WHERE offer_id=:offer AND provider_id=:provider
                  AND driver_id=:actor AND run_id IS NOT DISTINCT FROM :run FOR UPDATE
            """),
                    {
                        "offer": offer,
                        "run": run_id,
                        "provider": ctx.acting_provider_id,
                        "actor": ctx.principal_id,
                    },
                )
                .mappings()
                .first()
            )
            if not row:
                raise APIError(403, "FORBIDDEN", "Access denied.")
            if row["status"] != "offered":
                raise conflict("The offer already has a final response.")
            accepted = response == "accept"
            if accepted:
                self.check_current(conn, row)
            status = "accepted" if accepted else "rejected"
            conn.execute(
                text("""
                UPDATE c08_allocation.allocations SET status=:status
                WHERE offer_id=:offer
            """),
                {"offer": offer, "status": status},
            )
            return outcome(row, "assigned" if accepted else "unassigned", status)

        return self.command(
            ctx,
            run_id,
            key,
            "respond",
            {"offerId": str(offer), "response": response},
            apply,
        )


def outcome(row, code, status):
    return {
        "code": code,
        "acceptanceStatus": status,
        "correlationId": str(row["correlation_id"]),
        "assignmentRef": str(row["assignment_ref"]),
        "allocationId": str(row["allocation_id"]),
        "resourceId": str(row["resource_id"]),
        "resultingPlanVersion": row["plan_version"],
        "resultingResourceVersions": {str(row["resource_id"]): row["resource_version"]},
    }
