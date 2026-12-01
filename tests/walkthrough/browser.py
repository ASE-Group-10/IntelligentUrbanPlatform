"""Rehearse the documented human workflow against the disposable Compose stack."""

import json
import re
import secrets
import subprocess
import sys
from pathlib import Path
from urllib.request import Request, urlopen
from uuid import UUID, uuid4

import pexpect
from playwright.sync_api import TimeoutError as PlaywrightTimeout
from playwright.sync_api import expect, sync_playwright

ORIGIN = "http://127.0.0.1:15173"
PROOF = Path(".tmp/browser")


def create_account(role, password):
    email = f"{role}-{uuid4().hex[:8]}@example.org"
    request = Request(
        ORIGIN + "/auth/v1/signup",
        data=json.dumps({"email": email, "password": password}).encode(),
        headers={"Content-Type": "application/json"},
    )
    with urlopen(request, timeout=15) as response:
        return email, UUID(json.load(response)["user"]["id"])


def grant_roles(operator, driver):
    # These are fresh Auth user IDs. Only the isolated stack's C02 records are seeded.
    auth_container = subprocess.check_output(
        ["docker", "compose", "ps", "-q", "walkthrough-auth"], text=True
    ).strip()
    if not auth_container:
        raise RuntimeError("Start the isolated browser stack before seeding roles.")
    subprocess.run(
        [
            "docker",
            "compose",
            "exec",
            "-T",
            "db",
            "psql",
            "-U",
            "ulop",
            "-d",
            "ulop",
            "-v",
            "ON_ERROR_STOP=1",
            "-v",
            f"operator={operator}",
            "-v",
            f"driver={driver}",
            "-v",
            f"provider={uuid4()}",
        ],
        text=True,
        check=True,
        input="""
        begin;
        insert into c02_identity_access.providers
          values (:'provider', 'Dublin Transport');
        insert into c02_identity_access.profiles values
          (:'operator','Dublin operator',false), (:'driver','Dublin driver',false);
        insert into c02_identity_access.provider_memberships values
          (:'operator',:'provider','manager'), (:'operator',:'provider','operator'),
          (:'driver',:'provider','driver');
        commit;
        """,
    )


def sign_in(page, url, email, password):
    page.goto(url)
    form = page.get_by_role("form", name="Sign in")
    form.get_by_label("Email").fill(email)
    form.get_by_label("Password").fill(password)
    with page.expect_response(
        lambda r: r.url.endswith("/api/v1/identity/me")
    ) as identity:
        form.get_by_role("button", name="Sign in").click()
    assert identity.value.ok, (
        f"C02 identity lookup returned HTTP {identity.value.status}"
    )
    expect(page.get_by_role("button", name="Sign out")).to_be_visible()


def read_assignment(page):
    with page.expect_response(
        lambda r: "/api/v1/vehicle-assignments?" in r.url and r.request.method == "GET"
    ) as response:
        page.get_by_role("button", name="Refresh", exact=True).click()
    [assignment] = response.value.json()
    return assignment


def rehearse(operator, driver, guide, log):
    password = secrets.token_urlsafe(24)
    op_email, op_id = create_account("operator", password)
    driver_email, driver_id = create_account("driver", password)
    grant_roles(op_id, driver_id)
    sign_in(operator, ORIGIN + "/resources", op_email, password)
    operator.get_by_label("Identifier", exact=True).fill("DUB-01")
    operator.get_by_label("Name", exact=True).fill("Dublin test van")
    operator.get_by_role("button", name="Register resource").click()
    expect(
        operator.get_by_text("Dublin test van registered successfully")
    ).to_be_visible()

    operator.get_by_role("link", name=re.compile(r"^Deliveries\b")).first.click()
    operator.get_by_label("Delivery scope").select_option(label="Dublin simulation")
    operator.get_by_role("button", name="Dublin preset").click()
    operator.get_by_role("button", name="Submit delivery", exact=True).click()
    operator.get_by_role("link", name="Review plan").click()
    expect(operator.get_by_text("Awaiting confirmation · Version 1")).to_be_visible()
    expect(operator.get_by_text("Route: Eden Quay")).to_be_visible()
    print("Operator registered a van and opened the submitted v1 proposal.", flush=True)
    link = operator.url
    guide.logfile_read = log
    guide.expect_exact("Paste the full Review plan link:")
    guide.sendline(link)
    for label in ("Dublin test van", "Dublin driver"):
        guide.expect_exact(label)
        guide.expect_exact("Number (or q to cancel):")
        guide.sendline("1")
    guide.expect_exact("Then press Enter here:")
    operator.get_by_role("button", name="Confirm plan").click()
    expect(operator.get_by_text("Plan confirmed · Version 2")).to_be_visible()
    offer = operator.get_by_role("button", name="Send driver offer")
    for _ in range(10):
        if offer.is_visible():
            break
        operator.get_by_role("button", name="Refresh", exact=True).click()
        try:
            offer.wait_for(timeout=1500)
        except PlaywrightTimeout:
            continue
    offer.click()
    sign_in(driver, link, driver_email, password)
    driver.get_by_role("button", name="Accept offer").click()
    expect(driver.get_by_text("Driver accepted", exact=True)).to_be_visible()
    before = read_assignment(driver)
    print("Driver accepted the operator's v2 offer in a separate session.", flush=True)
    guide.sendline("")
    guide.expect(pexpect.EOF)
    guide.close()
    assert guide.exitstatus in (0, 1)
    log.flush()
    report = Path(log.name).read_text()
    for hop in range(3, 9):
        assert re.search(rf"(?m)^ +{hop} +[^\r\n]+ +PASS\s*$", report), report
    operator.reload()
    expect(operator.get_by_text("Plan confirmed · Version 3")).to_be_visible()
    expect(operator.get_by_text("Route: Abbey Street Lower")).to_be_visible()
    after = read_assignment(driver)
    assert before["planVersion"] == 2 and after["planVersion"] == 3
    for key in ("planId", "assignmentRef", "offerId", "deliveryId", "status"):
        assert before[key] == after[key] and after[key]
    assert after["status"] == "accepted"
    expect(driver.get_by_text(re.compile("Plan version 3"))).to_be_visible()
    closure = re.search(r"C06 published CityStateUpdated ([0-9a-f-]{36})", report)
    assert closure is not None
    replay = subprocess.run(
        [sys.executable, "scripts/dublin_walkthrough.py", "--from-plans"],
        input=link + "\n",
        text=True,
        capture_output=True,
        timeout=120,
    )
    log.write(replay.stdout)
    assert replay.returncode in (0, 1), replay.stderr
    assert f"Checking recorded closure {closure[1]}" in replay.stdout
    assert re.search(r"(?m)^ +8 +[^\r\n]+ +PASS\s*$", replay.stdout)
    print("Both users completed the same delivery. The accepted v2 offer survived v3.")


if __name__ == "__main__":
    with sync_playwright() as pw, (PROOF / "walkthrough.txt").open("w") as log:
        browser = pw.chromium.launch(channel="chrome")
        op = browser.new_page()
        driver = browser.new_page()
        guide = pexpect.spawn(
            sys.executable,
            ["scripts/dublin_walkthrough.py", "--from-plans"],
            encoding="utf-8",
            timeout=120,
        )
        try:
            rehearse(op, driver, guide, log)
        finally:
            for name, page in (("operator", op), ("driver", driver)):
                page.screenshot(path=PROOF / f"{name}.png")
            guide.close(force=True)
            browser.close()
