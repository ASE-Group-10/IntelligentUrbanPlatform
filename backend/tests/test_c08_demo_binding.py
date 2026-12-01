"""Local demo-bind fixture (hop 6): one provider, driver and eligible van."""

from uuid import UUID, uuid4

import psycopg
import pytest

from app.components.c05_planning.store import PostgresPlanStore
from app.components.c08_allocation.store import AllocationStore, has_driver_membership
from app.demo import c08_binding
from app.infrastructure.database import make_engine
from tests.c05_flow import flow as flow
from tests.test_resources import PAYLOAD


def test_requires_the_local_compose_service(monkeypatch, capsys):
    monkeypatch.delenv("C08_LOCAL_DEMO", raising=False)
    with pytest.raises(SystemExit):
        c08_binding.main(["6f777c7d-55ba-46fd-8a7c-60cdd766372b"])
    assert "demo-bind service" in capsys.readouterr().err


def test_fixture_is_idempotent_and_bindable(test_database_url):
    engine = make_engine(
        test_database_url.replace("postgres://", "postgresql+psycopg://").replace(
            "postgresql://", "postgresql+psycopg://"
        )
    )
    try:
        van = c08_binding.seed_fixture(engine, 86400)
        with psycopg.connect(test_database_url) as conn:
            conn.execute(
                "update c03_resource_management.resources "
                "set availability_observed_at = now() - interval '2 days' "
                "where id = %s",
                (van,),
            )
        assert c08_binding.seed_fixture(engine, 86400) == van
        store = AllocationStore(engine, 86400)
        with engine.begin() as conn:
            vehicle = store.vehicle(conn, c08_binding.PROVIDER_ID, van)
            assert vehicle is not None
            assert vehicle["details"]["vehicle_category"] == "van"
            assert has_driver_membership(
                conn, c08_binding.PROVIDER_ID, c08_binding.DRIVER_ID
            )
    finally:
        engine.dispose()


def test_browser_submission_binds_by_name_within_its_provider(
    flow, example, test_database_url, monkeypatch, capsys
):
    provider = UUID(flow.headers["X-Acting-Provider"])
    driver = uuid4()
    with psycopg.connect(test_database_url) as conn:
        conn.execute(
            "insert into c02_identity_access.profiles "
            "values (%s, 'Dublin driver', false)",
            (driver,),
        )
        conn.execute(
            "insert into c02_identity_access.provider_memberships "
            "values (%s,%s,'driver'),(%s,%s,'manager')",
            (driver, provider, flow.operator, provider),
        )
    client = flow.client
    run = flow.plan.run_scope.run_id
    submitted = client.post(
        "/api/v1/deliveries",
        params={"runId": str(run)},
        headers=flow.headers,
        json=example("submit-delivery-request.json"),
    )
    assert submitted.status_code == 201, submitted.text
    plan = UUID(submitted.headers["x-plan-id"])
    for label, weight in [("Small van", 1), ("Dublin van", 800)]:
        created = client.post(
            "/api/v1/resources",
            headers={**flow.headers, "Idempotency-Key": str(uuid4())},
            json={
                **PAYLOAD,
                "name": label,
                "external_identifier": label,
                "details": {**PAYLOAD["details"], "max_weight_kg": weight},
            },
        )
        assert created.status_code == 201, created.text
    store = AllocationStore(client.app.state.engine, 86400)
    plans = PostgresPlanStore(test_database_url)
    answers = iter(["x", "1", "1"])
    monkeypatch.setattr("builtins.input", lambda _: next(answers))
    selected = c08_binding.choose_binding(store, plans, run, plan)
    output = capsys.readouterr().out
    assert (
        "test provider" in output
        and "Dublin van" in output
        and "Dublin driver" in output
    )
    assert "Small van" not in output and "Enter a number" in output
    assert selected == (provider, UUID(created.json()["id"]), driver)
    c08_binding.bind_c05_proposal(store, plans, run, plan, *selected)
    with psycopg.connect(test_database_url) as conn:
        assert (
            conn.execute(
                "select provider_id,resource_id,driver_id "
                "from c08_allocation.demo_plans where run_id=%s and plan_id=%s",
                (run, plan),
            ).fetchone()
            == selected
        )
