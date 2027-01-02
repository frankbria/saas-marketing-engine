# SaaS Marketing Engine (SME)

SME takes a finished SaaS codebase and stands up and runs the marketing and monetization around
it: a landing site, a Stripe payment funnel, content across owned and social channels, and an
attributed revenue dashboard. A person steps in at three points:
1. approving the AI's strategy (brief, brand and pricing);
2. setting up accounts, payment and the domain;
3. a pre-launch QA click-through.

After go-live, content runs on a schedule. "Autonomous" covers the blog, Reddit, YouTube and the podcast;
X and Instagram are human-assisted. See [What it does to the outside world](#what-it-does-to-the-outside-world).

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

Posts are not approved one by one. The first per channel and a random 10% are spot-checked after
publishing, every channel has a kill switch, and anything published can be retracted.

## What it does to the outside world

Each run of SME acts on real accounts with your keys. Here is every external effect in the code, and what
gates it.

| Effect | When | Gate |
|---|---|---|
| **Anthropic API calls** (Claude Opus for strategy, brand, pricing and site copy; Haiku for per-file code summaries; the content generator and critic) | Strategy, setup, and every crank | Strategy and setup run when started from the dashboard. The crank runs unattended on each live product's cadence. Optional per-product monthly cap `token_budget_cents_month` (**default 0 = unlimited**). |
| **Stripe Product and recurring Price** created | Once per product, in setup | Only after you approve the strategy. Test or live mode follows the key you set (`sk_test_…` / `sk_live_…`). Customers pay through Stripe Checkout on the landing site. |
| **Landing site and nginx vhost** written to the product workspace | Setup | Reloading nginx, TLS and DNS are yours to do (scripts in `infra/deploy/`). |
| **Blog posts and podcast episodes** written to the product's site (with the RSS feed rebuilt) | Every crank, unattended | Channel enabled, not paused, product live |
| **Reddit self-posts** to the subreddit configured for the channel | Every crank, unattended | As above, plus the AI critic and a deterministic guard |
| **YouTube uploads** (public short videos) | Every crank, unattended | As above |
| **ElevenLabs narration** (billed) for videos and podcasts | When video or podcast content is generated | `SME_ELEVENLABS_API_KEY` set |
| **RunPod GPU pod** rented for video rendering and podcast music beds, then torn down after 10 idle minutes | When media jobs are queued | `SME_GPU_API_KEY` and a pod template set. Optional monthly cap `media_gpu_monthly_cap_cents` (**default 0 = unlimited**), checked against an estimated per-minute rate. |
| **Welcome email** to each captured lead, plus alert and digest emails to you | Lead capture, alerts, digests | SMTP configured. No drips or retries in v1. |

It **doesn't** buy ads, register domains or create accounts; those are on your setup checklist. Published items
aren't approved one by one. The first item on each channel and a random 10% are flagged for review *after*
publishing, and anything published can be retracted.

Before pointing it at live keys, set both monthly caps and leave Stripe in test mode until the QA gate passes.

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

Tests that call paid APIs (Anthropic, Stripe) skip when the corresponding API key is blank or
unset. To run the app against real services, copy `backend/.env.example` to `backend/.env` and
fill in the settings you need.

## Company postal address

Set `SME_COMPANY_POSTAL_ADDRESS` once for the whole installation in the systemd
environment file (see `infra/deploy/sme.env.example`) or locally in `backend/.env`.
Use one line with single quotes and literal `\n` separators so suite numbers
starting with `#` stay in the address. For example,

```dotenv
SME_COMPANY_POSTAL_ADDRESS='Sample Co\n1 Example Way\n#42\nExample City, ZZ 00000\nUnited States'
```

Leave it empty to omit the address. Restart the backend after editing the file.
New welcome emails and article previews pick it up immediately after restart.
Rebuild each landing page to refresh its footer and the article list. Saved copy
is reused without a model call. Republish earlier static articles to update their footers.

## CI

`ci.yml` runs tests on pull requests and pushes to `main`. Nothing deploys or publishes on merge. The GLM
review bot (`glm-review.yml`) runs on pull requests except Markdown-only ones and calls a paid model API.

## Contributing

Contributions are welcome. Start with [`CONTRIBUTING.md`](CONTRIBUTING.md), and look for issues
labelled [`good first issue`](https://github.com/frankbria/saas-marketing-engine/labels/good%20first%20issue).
Everyone taking part agrees to the [Code of Conduct](CODE_OF_CONDUCT.md).

Found a security problem? Please don't open a public issue. [`SECURITY.md`](SECURITY.md) says how
to report it privately.

## License

[MIT](LICENSE). The project's name and any logo are not covered by the license.
