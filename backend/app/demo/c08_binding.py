"""Bind a generated Dublin proposal to a local demo van and driver (hop 6).

The local Compose ``demo-bind`` service runs this before ``demo-confirm``::

    docker compose run --rm demo-bind "$plan" --run-id "$run"

It creates one fixture provider, operator, driver and C03 van (idempotent),
then binds them to the proposal through C08's own ``bind_c05_proposal``. C08
then allocates the van when C05 publishes ``PlanReady``. The driver is a
fixture identity and cannot sign in. Use ``--choose`` to select an existing
vehicle and driver for the submitting provider.

It connects only to the fixed loopback database inside the db container's
network namespace and ignores DATABASE_URL, like ``c12-local-setup``.
"""

import argparse
import os
import sys
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import insert

from app.components.c02_identity_access import records
from app.components.c04_delivery_management.store import deliveries
from app.components.c05_planning.store import PostgresPlanStore
from app.components.c08_allocation.store import AllocationStore
from app.components.resources.schemas import ResourceUpdate, resource_adapter
from app.components.resources.service import ResourceService
from app.config import get_settings
from app.demo.c08 import bind_c05_proposal
from app.demo.feed import load_scenario
from app.infrastructure.database import make_engine, resources
from app.integrations.mocks import MockAgentGateway, MockLocationGateway
from app.shared.auth import AuthContext

LOCAL_DSN = "postgresql+psycopg://ulop:ulop@127.0.0.1:5432/ulop"
LOCAL_LIBPQ = "postgres://ulop:ulop@127.0.0.1:5432/ulop?sslmode=disable"


def _fixture_id(name):
    return uuid5(NAMESPACE_URL, f"urn:ulop:local-demo:c08:{name}")


PROVIDER_ID = _fixture_id("provider")
OPERATOR_ID = _fixture_id("operator")
DRIVER_ID = _fixture_id("driver")
VAN_KEY = "local-demo-c08-van"
VAN = {
    "external_identifier": "LOCAL-DEMO-VAN",
    "name": "Local demo van",
    "resource_type": "vehicle",
    "address": "Dublin Depot (synthetic)",
    "latitude": 53.3498,
    "longitude": -6.2603,
    "observed_availability": "available",
    "details": {
        "vehicle_category": "van",
        "max_weight_kg": 800,
        "powertrain": "electric",
        "autonomous": False,
    },
}


def seed_fixture(engine, freshness_seconds):
    """Create the fixture provider, members and van once; return the van ID."""
    with engine.begin() as conn:
        conn.execute(
            insert(records.providers)
            .values(provider_id=PROVIDER_ID, provider_name="Local demo provider")
            .on_conflict_do_nothing()
        )
        for principal, name, roles in (
            (OPERATOR_ID, "Local demo operator", ("manager", "operator")),
            (DRIVER_ID, "Local demo driver", ("driver",)),
        ):
            conn.execute(
                insert(records.profiles)
                .values(principal_id=principal, display_name=name, platform_admin=False)
                .on_conflict_do_nothing()
            )
            for role in roles:
                conn.execute(
                    insert(records.memberships)
                    .values(principal_id=principal, provider_id=PROVIDER_ID, role=role)
                    .on_conflict_do_nothing()
                )
    context = AuthContext(
        principal_id=OPERATOR_ID,
        principal_type="user",
        acting_provider_id=PROVIDER_ID,
        roles=("manager", "operator"),
        provider_ids=(PROVIDER_ID,),
        platform_roles=(),
        correlation_id=uuid4(),
    )
    # A fixed idempotency key replays the same van on every later run.
    service = ResourceService(engine, freshness_seconds)
    _, van, _ = service.create(
        context,
        resource_adapter.validate_python(VAN),
        VAN_KEY,
        str(context.correlation_id),
        MockLocationGateway("matched"),
        MockAgentGateway("active"),
    )
    van_id = UUID(van["id"])
    current = service.get(context, van_id)
    if current["eligibility_reasons"] == ["availability_stale_or_unknown"]:
        # A fresh local fixture run provides a new observation of this synthetic
        # van. Leave all user-registered resources and other eligibility rules alone.
        service.update(
            context,
            van_id,
            ResourceUpdate(
                expected_version=current["version"], observed_availability="available"
            ),
            f"{VAN_KEY}:observe:{current['version']}",
            str(context.correlation_id),
            MockLocationGateway("matched"),
            MockAgentGateway("active"),
        )
    return van_id


def choose(label, choices, empty_hint):
    """Choose from displayed names; identifiers stay inside the local tool."""
    if not choices:
        raise ValueError(empty_hint)
    print(f"Select {label}:")
    for i, (identifier, name) in enumerate(choices, start=1):
        print(f"  {i}. {name} ({str(identifier)[-8:]})")
    while True:
        answer = input("Number (or q to cancel): ").strip()
        if answer.lower() == "q":
            raise ValueError("Selection cancelled before binding.")
        if (
            answer.isascii()
            and answer.isdecimal()
            and len(answer) <= len(str(len(choices)))
        ):
            number = int(answer)
            if 1 <= number <= len(choices):
                return choices[number - 1][0]
        print(f"Enter a number between 1 and {len(choices)}, or q.")


def choose_binding(store, plans, run, plan_id):
    """Pick a C02 driver and an eligible C03 van before C05 confirmation."""
    saved = plans.get_plan("simulation", run, plan_id)
    if (
        not saved
        or saved["status"] != "awaiting_confirmation"
        or len(saved["resourceNeeds"]) != 1
    ):
        raise ValueError(
            "Open a single-delivery proposal that is still awaiting confirmation."
        )
    need = saved["resourceNeeds"][0]
    with store.engine.connect() as conn:
        owner = conn.execute(
            select(records.providers.c.provider_id, records.providers.c.provider_name)
            .join(
                deliveries, deliveries.c.provider_id == records.providers.c.provider_id
            )
            .where(
                deliveries.c.run_id == run,
                deliveries.c.delivery_id == UUID(need["deliveryId"]),
            )
        ).one_or_none()
    if owner is None:
        raise ValueError(
            "The submitting provider could not be found in this local stack."
        )
    provider, name = owner
    print(f"Using the submitting provider: {name}")
    with store.engine.begin() as conn:
        conn.execute(
            text("select set_config('app.provider_id', :provider, true)"),
            {"provider": str(provider)},
        )
        vehicles = conn.execute(
            select(resources)
            .where(
                resources.c.provider_id == provider,
                resources.c.resource_type == "vehicle",
            )
            .order_by(resources.c.name, resources.c.id)
        ).mappings()
        vans = [
            (
                row["id"],
                f"{row['name']} [{row['external_identifier']}, "
                f"{row['details']['max_weight_kg']} kg]",
            )
            for row in vehicles
            if row["details"]["vehicle_category"] == need["resourceKind"]
            and row["details"]["max_weight_kg"] >= need["capacity"]["amount"]
            and store.resources.present(row)["planning_eligible"]
        ]
        drivers = conn.execute(
            select(records.profiles.c.principal_id, records.profiles.c.display_name)
            .join(
                records.memberships,
                records.memberships.c.principal_id == records.profiles.c.principal_id,
            )
            .where(
                records.memberships.c.provider_id == provider,
                records.memberships.c.role == "driver",
            )
            .order_by(records.profiles.c.display_name, records.profiles.c.principal_id)
        ).all()
    van = choose(
        "a vehicle",
        vans,
        "No eligible vehicle fits this delivery. "
        "Check its provider, capacity and availability in Resources.",
    )
    driver = choose(
        "the driver who will sign in",
        drivers,
        "Assign a C02 driver to this provider and try again.",
    )
    return provider, van, driver


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("plan_id", type=UUID, help="proposal from app.demo.c05")
    parser.add_argument("--run-id", type=UUID, help="default: Dublin fixture run")
    parser.add_argument(
        "--choose",
        action="store_true",
        help="select an existing provider, vehicle and driver by name",
    )
    args = parser.parse_args(argv)
    if os.environ.get("C08_LOCAL_DEMO") != "1":
        parser.error("Use the local Compose demo-bind service")
    run_id = args.run_id or load_scenario().run_id
    settings = get_settings()
    engine = make_engine(LOCAL_DSN)
    try:
        with engine.connect() as conn:
            if conn.execute(text("select current_database()")).scalar() != "ulop":
                parser.error("demo-bind only runs against the local Compose database")
        store = AllocationStore(engine, settings.availability_max_age_seconds)
        plans = PostgresPlanStore(LOCAL_LIBPQ)
        try:
            if args.choose:
                provider, van, driver = choose_binding(
                    store, plans, run_id, args.plan_id
                )
            else:
                van = seed_fixture(engine, settings.availability_max_age_seconds)
                provider, driver = PROVIDER_ID, DRIVER_ID
            bind_c05_proposal(
                store,
                plans,
                run_id,
                args.plan_id,
                provider,
                van,
                driver,
            )
        except ValueError as error:
            print(f"demo-bind: {error}", file=sys.stderr)
            return 1
        except (KeyboardInterrupt, EOFError):
            print("Selection cancelled before binding.", file=sys.stderr)
            return 1
    finally:
        engine.dispose()
    print(
        f"Bound van {van} and driver {driver} to planId="
        f"{args.plan_id} runId={run_id}. Confirm the proposal next."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
