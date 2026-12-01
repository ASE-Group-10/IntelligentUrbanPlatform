# Intelligent Urban Logistics Optimisation Platform

CS7CS3 Advanced Software Engineering — Group 10.

A platform for coordinating urban deliveries using resource agents, city conditions,
planning, policy knowledge, and explainable decisions.

## UC01 local implementation

A FastAPI resource module and a small browser test desk are now available. See
[backend setup and API documentation](backend/README.md) for startup, mock scenarios,
database setup, and checks. Start from the repository root with:

```sh
uv sync --project backend --locked
uv run --directory backend uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
```

Open <http://127.0.0.1:8000>. This increment uses real configured database persistence
and explicit mocks for authentication, mapping, and resource-agent activation.
The broader application structure below remains a plan.

This README defines the thin-slice scope and collaboration baseline. Implementation,
deployment, and automated checks must be verified in the application repository;
these documents do not indicate that those facilities already exist.

## Thin-slice goal

Deliver one repeatable scenario across all twelve architectural components:

1. Authenticate a user, register resources, and submit delivery requests.
2. Read city conditions and retrieve applicable logistics policy evidence.
3. Generate a feasible plan and present its explanation.
4. Obtain operator confirmation, publish `PlanReady`, and process resource allocation.
5. Obtain driver acceptance before executable dispatch where required.
6. Inject a road closure, detect its impact, and save a revised plan.
7. Display basic labelled KPIs and replay the recorded run without live side effects.

Use a small Dublin scenario: two deliveries, a van, a cargo bike, a depot, and a
small curated knowledge corpus. Start with simple feasible algorithms. Label
simulation inputs and test substitutes explicitly.

The planning milestone is **27 November 2026**, subject to course announcements.

## Architecture and responsibilities

| Component | Responsibility |
| --- | --- |
| C01 — Web Interface | Forms, map, confirmation, driver response, explanations, KPIs, and replay controls |
| C02 — Identity and Access | Authentication and role/scope authorisation |
| C03 — Resource Management | Resource profiles, capabilities, observed availability, and eligibility |
| C04 — Delivery Management | Validated delivery requests, constraints, and progress |
| C05 — Planning and Replanning | Feasible proposals, confirmed plans, revisions, and plan versions |
| C06 — City Monitoring | Observations, current City State, history, and data quality |
| C07 — Disruption Detection | Impact assessment and relevant replanning triggers |
| C08 — Allocation and Resource Agents | Agent proposals, commitments, UC04 acceptance, and execution status |
| C09 — Logistics Knowledge | Trusted current corpus, retrieval, applicability, and provenance |
| C10 — Decision Records and Explanation | Immutable decision-time evidence and grounded explanations |
| C11 — KPI Analytics | Read-only indicators with units, coverage, timestamps, and estimate labels |
| C12 — Simulation and Replay | Reproducible runs, recording, and isolated playback |

Important boundaries:

- C05 saves plans; C08 commits resources. A saved plan does not imply allocation.
- Driver acceptance belongs to UC04. Agent acknowledgement is a separate state.
- C06 owns City State. C07 evaluates disruptions and requests separate replanning.
- C10 preserves the evidence used at decision time. Historical explanations do not
  retrieve replacement evidence from today's C09 corpus.
- Replay cannot write live state or publish live commands.
- Related authoritative state, decision evidence, and outbox entries commit
  atomically. Consumers handle duplicate delivery and entity-version checks.

## Proposed working pairs

These pairings build on the previous use-case assignments. Confirm them at kickoff.
They coordinate work; code remains collectively owned.


| Pair / developer | Assigned scope | Components |
|---|---|---|
| **Julian + Jolin** | UC01 Register logistics resource; UC02 Submit delivery request | C03, C04 |
| **Ye + Zecheng** | UC03 Generate delivery plan; UC07 Replan deliveries | C05 |
| **Shixian + Oscar** | UC04 Assign vehicle; UC08 Negotiate resource allocation | C08 |
| **Bruno + Alejandro** | UC05 Monitor city conditions; UC06 Detect disruption | C06, C07 |
| **Qingyuan + Bangchen** | UC09 Query logistics knowledge; UC10 Explain logistics decision | C09, C10 |
| **Jolin + Qingyuan** | UC11 Monitor KPIs; UC12 Replay simulation | C11, C12 |

UC11 and UC12 remain assigned to Jolin until the team agrees a handover. The proposed
support split is UC11 to Qingyuan/Bangchen and UC12 to Bruno/Alejandro, with Jolin
providing the requirements handover. Record the agreed decision in an issue.

C01 views are delivered alongside each workflow. Assign a named coordinator for
the shared C01 layout and C02 authentication during bootstrap.

## Technical baseline

- Frontend: React and TypeScript.
- Backend: a modular Python/FastAPI core with separate workers where needed.
- Messaging: RabbitMQ and versioned JSON events.
- Persistence: Supabase-managed PostgreSQL; PostGIS and pgvector where required.
- Local integration: Docker Compose.
- Deployment: select AWS or Azure; frontend hosting remains a separate choice.

The twelve components are logical boundaries, not a requirement for twelve
independently deployed services.

## Getting started

1. Clone the team repository and check out `develop`.
2. Read [CONTRIBUTION.md](CONTRIBUTION.md) before making changes.
3. Select a small issue and agree affected contracts with the consuming pair.
4. Create a feature branch from the latest `develop`.
5. Implement with your partner, test, and open a pull request into `develop`.

For guidance on choosing between User story, Technical task, and Bug report,
see [Choosing an issue template](CONTRIBUTION.md#choosing-an-issue-template).

Replace `<REPOSITORY_URL>` with the real team repository URL:

```sh
git clone <REPOSITORY_URL> urban-logistics-platform
cd urban-logistics-platform
git switch develop
git pull --ff-only origin develop
git switch -c feature/1-resource-registration
```

The repository administrator must create `develop` before this workflow is used.
See the one-time bootstrap procedure in [CONTRIBUTION.md](CONTRIBUTION.md).

### Application bootstrap checklist

The first implementation issue must add and verify:

- Supported Python and Node versions and dependency lockfiles.
- Backend and frontend dependency-installation commands.
- `.env.example` with non-secret variable names and local configuration guidance.
- Docker Compose services and documented startup/shutdown commands.
- Versioned migrations and a repeatable synthetic seed dataset.
- Exact commands for tests, formatting, linting, type checks, and builds.
- Automated PR checks using those same commands.

Add executable setup commands here when they have been verified from a clean clone.
Keep local secrets out of Git; privileged database keys never belong in the browser.

### Local database

Start Postgres and apply migrations with Docker Compose and dbmate:

```sh
cp .env.example .env
docker compose up -d db
docker compose run --rm dbmate up
```

See [database/README.md](database/README.md) for migration conventions.

### Event chain demo

`docker compose up -d --build` also builds the backend image, applies the
migrations and starts the API on <http://127.0.0.1:8000> (the frontend dev
server proxies `/api` to it), the C05 and C06 outbox publishers and the C07 and C08
workers. Sign-in needs `SUPABASE_URL` in `backend/.env`. Then
`docker compose run --rm demo-feed` sends the scenario's road closure through
C06 → RabbitMQ → C07. See [backend/README.md](backend/README.md#demo-road-closure-through-c06-and-c07).

### Walking-skeleton check (#72)

From the repository root with Compose running, use Python 3.12 to walk through
the Dublin proposal, confirmation and detour. The same commands work in PowerShell,
Command Prompt and POSIX shells (use `python3` if needed).

- **Run the local fixture:** `python scripts/dublin_walkthrough.py`. This loads
  the Dublin corpus, generates a fresh proposal, binds the fixture van, confirms
  the plan and checks the closure. Hop 6 reports `WIRED` for the allocated van.
  The fixture driver cannot sign in to accept an offer.
- **Test with an operator and a driver:** load the [Dublin policy corpus](contracts/components/c05-planning/internal.md#run-the-dublin-replan).
  Both users need a role for the same provider. A manager can register an
  available van in **Resources** first. Sign in as the operator. On **Deliveries**,
  submit the **Dublin simulation** preset with a current delivery window. Open
  **Review plan** before confirming. Run `python scripts/dublin_walkthrough.py --from-plans`
  and paste that page's URL at the prompt. The tool finds the submitting provider.
  Pick the van and driver by name. Click **Confirm plan**. Under **Vehicle
  assignments**, click **Refresh** if the van hasn't appeared, then **Send driver offer**.
  Open the same link in a private window or another browser profile, sign in
  as the selected driver, and click **Accept offer**. Once **Driver accepted**
  appears, press Enter in the terminal. After the checker runs, reload the
  operator's page to see **Version 3** and **Abbey Street Lower**. To recheck
  this delivery, run the same command and paste the same link.

The final report uses the existing #72 exit codes. A partial result exits 1,
including on the fixture path. Exit 2 means the walkthrough stopped before the
report. The explicit-ID commands below are also available.

With the stack up, `scripts/hello-world.sh` checks every hop of the hello-world
path and prints one line per hop: `PASS`, `STUB` (exercised, other side is a
labelled stub), `WIRED` (connection available, hop partly verified),
`SKIPPED` or `MISSING`. It reads the simulation `runId` and `correlationId`
from [the Dublin scenario](fixtures/dublin-scenario.json) and prints both before
checking the stack. With `ULOP_TOKEN` and no plan ID, the check submits one new
Dublin delivery to C04, verifies that it generated a proposal, and prints a
Plans link. In C01, an operator can also start from **Deliveries → Dublin
simulation → Submit delivery → Review plan**. After confirming the proposal, run
`scripts/hello-world.sh --run-id <run-uuid> --correlation-id <delivery-trace-uuid> --plan-id <confirmed-plan-uuid>`.
On Windows, `python scripts/hello_world.py` accepts the same arguments. By
default this plan-specific check injects a fresh closure observation and follows that event
through C06 and C07 under the selected run and trace. For hop 8, first confirm
a delivery whose window allows the detour at the time of the check. The script
matches the closure to the revised `PlanReady` by `causationId` and verifies
that C08 acknowledged the published event ID. Supplying `--plan-id` also
checks the original C04 submission and handoff, the proposal's C10 decision and C09 evidence,
and C08's receipt of the confirmation event. Add
`--closure-event-id <closure-uuid>` to inspect the same run again without
injecting another road closure. See the [Dublin acceptance instructions](contracts/components/c05-planning/internal.md#run-the-dublin-replan)
for the evidence required at each hop.
Set `ULOP_TOKEN` to a Supabase access token
to also run the signed-in hops. It exits 1 until every hop passes.

### Frontend

```sh
cd frontend && npm ci && npm run dev
```

See [frontend/README.md](frontend/README.md) for checks, structure and conventions.

### API contract documentation

Component-owned contract documents live under
`contracts/components/<component>/`. CI discovers OpenAPI, AsyncAPI, and
internal Markdown contracts, validates them, and builds them into one
documentation site. Run the documentation locally with:

```sh
npm ci
python3 -m pip install mkdocs-material
npm run contracts:lint
npm run contracts:build
cd dist && python3 -m http.server 8080
```

Open <http://localhost:8080/> in a browser. Successful pushes to `develop`
publish the documentation at:

<https://ase-group-10.github.io/IntelligentUrbanPlatform/>

Pull requests and feature branches only lint/build the documentation and upload
an artifact; they do not publish public pages. Enable GitHub Pages with the
`gh-pages` branch as its source before using the published URLs.

## Suggested repository structure

Create this structure as implementation begins; it is not an inventory of existing files.

```text
.
├── README.md
├── CONTRIBUTION.md
├── frontend/              # C01 presentation
├── backend/
│   ├── app/
│   │   ├── components/    # C02–C12 modules behind explicit interfaces
│   │   └── infrastructure/ # Auth, persistence, broker, and connector adapters
│   └── tests/
├── contracts/             # Versioned API/event schemas and example payloads
├── database/migrations/
├── fixtures/              # Synthetic scenario data and recorded test inputs
├── docs/                  # Setup, decisions, architecture, and demo instructions
└── .github/workflows/     # Automated checks when implemented
```

## Integration order

1. Resources and requests → initial planner.
2. Knowledge and saved evidence → planning and explanation.
3. Confirmed plan → `PlanReady` → allocation → UC04 driver acceptance.
4. City change → disruption detection → saved revision.
5. Operational records → KPIs and isolated replay.

Agree shared fields and examples first. Pairs may develop against those examples,
but the demonstration must exercise actual integrated components.

## Git Flow

`develop` holds integrated work. `main` holds tagged, verified releases.
Short feature branches merge into `develop`; release and hotfix branches follow
the procedures in [CONTRIBUTION.md](CONTRIBUTION.md).

## Thin-slice completion

- The demonstration runs from a documented, clean setup.
- Every component participates in executable behaviour.
- Authorisation, capacity integrity, idempotency, and version conflicts are checked.
- Plans, allocations, driver acceptance, and receipts are displayed accurately.
- Decision evidence survives knowledge-corpus updates.
- Replay has no live side effects.
- Test results, incomplete integrations, and limitations are documented.
