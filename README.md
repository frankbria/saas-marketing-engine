# SaaS Marketing Engine (SME)

SME takes a finished SaaS codebase and stands up and runs the marketing and monetization around
it: a landing site, a Stripe payment funnel, content across owned and social channels, and an
attributed revenue dashboard. People step in at only two gates: account, payment and domain
setup, and a pre-launch QA click-through. Everything between and after those gates runs on a
schedule.

It is built for **one owner running several of their own products**. It is not a multi-tenant
SaaS: there is no tenant auth or per-customer isolation, by design (see [`PRD.md`](PRD.md) §1).

> **Status: pre-1.0, under active development.** Every stage below is implemented and covered by
> the CI test suite. Running the first real product through it is the acceptance test that is
> still open ([#34](https://github.com/frankbria/saas-marketing-engine/issues/34)). Expect
> breaking changes.

## How it works

```
 finished codebase + description
        │
   STRATEGY   AI reads the code and the market → marketing brief, brand kit, pricing
        │     (the owner reviews and approves in the dashboard)
   SETUP      templated landing site + funnel (Stripe, email capture, UTM attribution),
        │     channel credentials, automatic funnel smoke test, human setup checklist
   QA GATE    a person runs the generated click-through checklist; a failure blocks go-live
        │
   CRANK      on a schedule, per channel: generate → AI critic + deterministic guard →
        │     publish (blog, Reddit, YouTube, podcast) → record reach → heartbeat
        ▼
 live product with an attributed funnel and revenue dashboard
```

Posts are not approved one by one. A random sample is spot-checked asynchronously, every
channel has a kill switch, and anything published can be retracted.

## Repository layout

| Path | What lives there |
|---|---|
| `backend/` | FastAPI app (Python 3.13, [uv](https://docs.astral.sh/uv/)): the private operator API, the public funnel API, the scheduler and the crank. See [`backend/README.md`](backend/README.md). |
| `dashboard/` | Next.js operator dashboard. See [`dashboard/README.md`](dashboard/README.md). |
| `site-template/` | The Jinja template every generated landing site is built from. |
| `infra/` | Local dev services (Postgres, Redis), deploy scripts for a single VPS, and the GPU media worker image. |
| `PRD.md`, `TECH_SPEC.md`, `USER_STORIES.md` | The design: requirements, architecture and the story-level plan. |
| `tasks/` | Working notes from development (`todo.md` for the current plan, `lessons.md` for what went wrong and why). |

## Quick start

You need Python 3.13 with [uv](https://docs.astral.sh/uv/), Node 24 (see `.nvmrc`), and
optionally Docker for Postgres and Redis.

```bash
# backend
cd backend
uv sync
uv run uvicorn app.main:app --reload --port 8010    # http://localhost:8010/health
SME_CELERY_BROKER_URL=redis://localhost:6390/1 uv run pytest   # keeps tests off your real Redis queue

# dashboard (second terminal)
cd dashboard
npm install
npm run dev -- --hostname 127.0.0.1 --port 3010   # http://localhost:3010, loopback only
```

SQLite is the default database, so the backend runs with no other services. The media queue
and the Postgres migration path need Postgres and Redis:

```bash
# from the repository root
docker compose -f infra/compose.dev.yml up -d --wait   # returns once both are healthy
# then point the backend at them (compose uses non-default host ports) and
# start, or restart, uvicorn in the same shell: settings are read at startup
export SME_DATABASE_URL=postgresql+psycopg://sme:sme@localhost:5440/sme
export SME_CELERY_BROKER_URL=redis://localhost:6390/0
```

Tests that call paid APIs (Anthropic, Stripe) skip themselves unless `SME_ANTHROPIC_API_KEY` or
`SME_STRIPE_API_KEY` is set, so you can run the whole suite without spending anything. To run
the app against real services, copy `backend/.env.example` to `backend/.env` and fill it in; it
lists every setting with its default. Delete any key line you leave blank, because an empty key
currently counts as set (see [`CONTRIBUTING.md`](CONTRIBUTING.md)).

## Contributing

Contributions are welcome. Start with [`CONTRIBUTING.md`](CONTRIBUTING.md), and look for issues
labelled [`good first issue`](https://github.com/frankbria/saas-marketing-engine/labels/good%20first%20issue).
Everyone taking part agrees to the [Code of Conduct](CODE_OF_CONDUCT.md).

Found a security problem? Please don't open a public issue. [`SECURITY.md`](SECURITY.md) says how
to report it privately.

## License

[MIT](LICENSE). The project's name and any logo are not covered by the license.
