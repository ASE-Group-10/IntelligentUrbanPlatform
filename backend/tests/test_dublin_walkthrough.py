"""Exercise the documented keystrokes, original trace and closure gate."""

import importlib
import json
from pathlib import Path
from urllib.parse import urlencode
from uuid import uuid4

import pytest


@pytest.fixture
def guide(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "scripts"))
    return importlib.import_module("dublin_walkthrough")


@pytest.fixture
def link():
    return "http://localhost:5173/plans?" + urlencode(
        {
            "scope": "simulation",
            "runId": uuid4(),
            "correlationId": uuid4(),
            "planId": uuid4(),
        }
    )


def test_fixture_uses_one_trace_from_generation_to_checker(guide, monkeypatch):
    calls = []
    plan = str(uuid4())

    def compose(*args, input_text=None):
        calls.append(args)
        if "app.demo.c05" in args:
            assert json.loads(input_text)["deliveryId"] and "--fresh" in args
            return json.dumps(
                {"planId": plan, "runScope": {"scope": "simulation", "runId": args[-3]}}
            )
        return ""

    monkeypatch.setattr(guide.checker, "compose", compose)
    monkeypatch.setattr(
        guide.checker,
        "saved_plan_evidence",
        lambda *_: {"confirmation": {"ok": True, "eventId": "v2"}},
    )
    monkeypatch.setattr(
        guide.checker, "allocation_evidence", lambda *_: (True, "2", "allocated", "v2")
    )
    checked = []
    monkeypatch.setattr(guide.checker, "main", lambda args: checked.append(args) or 1)
    assert guide.main([]) == 1
    _, generation, binding, confirmation = calls
    run, trace = generation[-3], generation[-1]
    assert binding[-4:] == ("demo-bind", plan, "--run-id", run)
    assert confirmation[-6:] == (
        "demo-confirm",
        plan,
        "--run-id",
        run,
        "--correlation-id",
        trace,
    )
    assert checked == [["--run-id", run, "--correlation-id", trace, "--plan-id", plan]]


@pytest.mark.parametrize("change", ["&runId=", "live", "incomplete", "invalid"])
def test_invalid_link_stops_before_compose(guide, link, change, monkeypatch):
    link = {
        "live": link.replace("simulation", "live"),
        "incomplete": link.split("&planId")[0],
        "invalid": link + "x",
        "&runId=": link + change,
    }[change]
    monkeypatch.setattr("builtins.input", lambda _: link)
    monkeypatch.setattr(
        guide.checker, "compose", lambda *_: pytest.fail("unexpected Compose call")
    )
    assert guide.main(["--from-plans"]) == 2


@pytest.mark.parametrize(
    "status,event,expected",
    [("accepted", "v2", 1), ("offered", "v2", 2), ("accepted", "another-event", 2)],
)
def test_browser_gates_closure_on_selected_plans_acceptance(
    guide, link, monkeypatch, status, event, expected
):
    context = guide.plan_context(link)
    inputs = iter([link, ""])
    monkeypatch.setattr("builtins.input", lambda _: next(inputs))
    snapshots = iter(
        [
            {
                "origin": "c04-submission",
                "generation": {"ok": True},
                "confirmation": {"ok": False},
            },
            {"confirmation": {"ok": True, "eventId": "v2"}},
        ]
    )
    allocations = iter([(False, "", "", ""), (True, "2", status, event)])
    monkeypatch.setattr(
        guide.checker, "saved_plan_evidence", lambda *_: next(snapshots)
    )
    monkeypatch.setattr(
        guide.checker, "allocation_evidence", lambda *_: next(allocations)
    )
    bound, checked = [], []
    monkeypatch.setattr(guide.subprocess, "run", lambda args, **kw: bound.append(args))
    monkeypatch.setattr(guide.checker, "main", lambda args: checked.append(args) or 1)
    monkeypatch.setattr(guide.checker, "WAIT_SECONDS", 0)
    assert guide.main(["--from-plans"]) == expected
    assert bound[0][-5:] == [
        "demo-bind",
        context["planId"],
        "--run-id",
        context["runId"],
        "--choose",
    ]
    assert checked == (
        [
            [
                "--run-id",
                context["runId"],
                "--correlation-id",
                context["correlationId"],
                "--plan-id",
                context["planId"],
            ]
        ]
        if expected == 1
        else []
    )


def test_reopening_revised_browser_plan_inspects_recorded_closure(
    guide, link, monkeypatch
):
    context = guide.plan_context(link)
    cause = str(uuid4())
    monkeypatch.setattr("builtins.input", lambda _: link)
    monkeypatch.setattr(
        guide.checker,
        "saved_plan_evidence",
        lambda *_: {
            "origin": "c04-submission",
            "generation": {"ok": True},
            "revisionCauseEventId": cause,
        },
    )
    checked = []
    monkeypatch.setattr(guide.checker, "main", lambda args: checked.append(args) or 1)
    assert guide.main(["--from-plans"]) == 1
    assert checked == [
        [
            "--run-id",
            context["runId"],
            "--correlation-id",
            context["correlationId"],
            "--plan-id",
            context["planId"],
            "--closure-event-id",
            cause,
        ]
    ]
