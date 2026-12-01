"""Run the local Dublin walkthrough with a fresh fixture or a browser Plans link."""

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit
from uuid import uuid4

import hello_world as checker

EXAMPLE = (
    Path(__file__).resolve().parents[1]
    / "contracts/components/c04-delivery-management/examples/delivery-submitted.json"
)


def plan_context(link: str) -> dict[str, str]:
    url = urlsplit(link.strip())
    query = parse_qs(url.query, keep_blank_values=True)
    if (
        url.scheme not in ("", "http", "https")
        or url.path.rstrip("/") != "/plans"
        or query.get("scope") != ["simulation"]
    ):
        raise ValueError("Paste the Review plan link for a Dublin simulation delivery.")
    context = {"scope": "simulation"}
    for key in ("runId", "correlationId", "planId"):
        values = query.get(key, [])
        if len(values) != 1:
            raise ValueError(f"The Plans link must contain exactly one {key}.")
        try:
            context[key] = checker.uuid4_arg(values[0])
        except (ValueError, argparse.ArgumentTypeError) as exc:
            raise ValueError(f"The {key} in the Plans link must be a UUIDv4.") from exc
    return context


def fresh_fixture() -> dict[str, str]:
    run = json.loads(checker.SCENARIO_PATH.read_text(encoding="utf-8"))["runId"]
    trace = str(uuid4())
    print(
        "Loading the Dublin policy corpus and generating a fresh proposal.", flush=True
    )
    print(
        checker.compose(
            "exec",
            "-T",
            "api",
            "python",
            "-m",
            "app.components.c09_logistics_knowledge.demo_corpus",
        ).strip()
    )
    proposal = json.loads(
        checker.compose(
            "exec",
            "-T",
            "api",
            "python",
            "-m",
            "app.demo.c05",
            "--fresh",
            "--run-id",
            run,
            "--correlation-id",
            trace,
            input_text=EXAMPLE.read_text(encoding="utf-8"),
        )
    )
    plan = proposal["planId"]
    if proposal["runScope"] != {"scope": "simulation", "runId": run}:
        raise ValueError("C05 returned a proposal outside the requested simulation.")
    context = plan_context(
        "/plans?"
        + urlencode(
            {
                "scope": "simulation",
                "planId": plan,
                "runId": run,
                "correlationId": trace,
            }
        )
    )
    print(
        "Binding the fixture driver and van, then confirming the proposal.", flush=True
    )
    checker.compose("run", "--rm", "-T", "demo-bind", plan, "--run-id", run)
    checker.compose(
        "run",
        "--rm",
        "-T",
        "demo-confirm",
        plan,
        "--run-id",
        run,
        "--correlation-id",
        trace,
    )
    return context


def browser_binding(context: dict[str, str], saved: dict) -> None:
    plan, run = context["planId"], context["runId"]
    bound, _, status, _ = checker.allocation_evidence(run, plan)
    if not bound:
        if saved["confirmation"]["ok"] or saved["confirmation"].get(
            "pendingPublication"
        ):
            raise ValueError(
                "This plan was confirmed before binding. Submit a fresh delivery."
            )
        # Inherit stdin/stdout: the tester picks named records in the local container.
        subprocess.run(
            [
                "docker",
                "compose",
                "run",
                "--rm",
                "-T",
                "demo-bind",
                plan,
                "--run-id",
                run,
                "--choose",
            ],
            check=True,
        )
    if status != "accepted":
        input(
            "In Plans, confirm the plan and send the driver an offer. "
            "Sign in as that driver and accept it. Then press Enter here: "
        )


def walkthrough(from_plans: bool) -> int:
    if from_plans:
        context = plan_context(input("Paste the full Review plan link: "))
    else:
        context = fresh_fixture()
    run, trace, plan = (context[k] for k in ("runId", "correlationId", "planId"))
    args = ["--run-id", run, "--correlation-id", trace, "--plan-id", plan]
    if from_plans:
        saved = checker.saved_plan_evidence(context, None)
        if not saved["generation"]["ok"] or saved["origin"] != "c04-submission":
            raise ValueError(
                "No matching C04 submission. Copy Review plan from this local stack."
            )
        if not saved.get("revisionCauseEventId"):
            browser_binding(context, saved)
    else:
        print(
            "The fixture driver cannot sign in. Hop 6 reports the allocation as WIRED."
        )
    expected_status = "accepted" if from_plans else "allocated"
    deadline = time.monotonic() + checker.WAIT_SECONDS
    while True:
        saved = checker.saved_plan_evidence(context, None)
        if cause := saved.get("revisionCauseEventId"):
            print("Rechecking the recorded closure for this plan.", flush=True)
            return checker.main([*args, "--closure-event-id", cause])
        _, version, status, event = checker.allocation_evidence(run, plan)
        confirmation = saved["confirmation"]
        if (
            confirmation["ok"]
            and version == "2"
            and event == confirmation["eventId"]
            and status == expected_status
        ):
            break
        if time.monotonic() >= deadline:
            detail = (
                confirmation["detail"]
                if not confirmation["ok"]
                else status or "pending"
            )
            hint = (
                "Finish the steps in Plans and run --from-plans again."
                if from_plans
                else "Check the c05-publisher and c08-worker Compose logs."
            )
            raise ValueError(
                f"Closure not sent. Expected {expected_status} at v2 "
                f"for this confirmation. Observed: {detail}. {hint}"
            )
        time.sleep(1)
    print(
        "Checking the Dublin closure and detour. The final report covers all #72 hops.",
        flush=True,
    )
    return checker.main(args)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--from-plans",
        action="store_true",
        help="paste a Review plan link and use a signed-in driver",
    )
    args = parser.parse_args(argv)
    try:
        return walkthrough(args.from_plans)
    except (EOFError, KeyboardInterrupt):
        print("Walkthrough stopped.", file=sys.stderr)
        return 2
    except (OSError, RuntimeError, ValueError, subprocess.CalledProcessError) as exc:
        print(f"Dublin walkthrough: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
