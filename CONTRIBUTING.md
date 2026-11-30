# Contributing to SaaS Marketing Engine

Thanks for helping. This guide covers setting up, the conventions the codebase follows, and what
a pull request needs before it can merge.

By taking part you agree to the [Code of Conduct](CODE_OF_CONDUCT.md). Security problems go
through [`SECURITY.md`](SECURITY.md), never a public issue.

## Before you start

- **Small fixes** (typos, docs, an obvious bug with a test): open a pull request directly.
- **Anything bigger:** comment on an existing issue, or open one, and describe what you plan
  to do before you write much code. The design in [`PRD.md`](PRD.md) and
  [`TECH_SPEC.md`](TECH_SPEC.md) rules some things out on purpose (multi-tenancy, paid ads,
  per-post human approval). A quick check saves you a rejected PR.
- **New here?** Issues labelled
  [`good first issue`](https://github.com/frankbria/saas-marketing-engine/labels/good%20first%20issue)
  are scoped to be done without knowing the whole system.

## Set up

You need Python 3.13 with [uv](https://docs.astral.sh/uv/), Node 24 (`.nvmrc`), and optionally
Docker for Postgres and Redis.

```bash
git clone https://github.com/YOUR-USERNAME/saas-marketing-engine.git
cd saas-marketing-engine

# backend (the tests need no .env file). The broker URL keeps the tests off any Redis a
# running SME instance uses; with nothing on port 6390 the Redis tests simply skip.
export SME_CELERY_BROKER_URL=redis://localhost:6390/1
(cd backend && uv sync && uv run pytest)

# dashboard
(cd dashboard && npm install && npm run test)

# git hooks: ruff + black on the backend, eslint + tsc on the dashboard
pre-commit install
```

Optional services, needed for the media-queue and Postgres tests (they skip themselves
otherwise):

```bash
docker compose -f infra/compose.dev.yml up -d --wait   # returns once both are healthy
# a separate database for the tests: they drop and recreate every table in it
docker compose -f infra/compose.dev.yml exec postgres createdb -U sme sme_test
export SME_TEST_POSTGRES_URL=postgresql+psycopg://sme:sme@localhost:5440/sme_test
# the tests keep using Redis database 1 (set above), never the dev backend's database 0
```

Never point `SME_TEST_POSTGRES_URL` at a database holding data you want to keep. The media
tests also clear the `media` queue on their Redis database, so keep it separate from the one a
running backend uses.

**You don't need any paid API keys.** Tests that call Anthropic or Stripe skip unless
`SME_ANTHROPIC_API_KEY` or `SME_STRIPE_API_KEY` is set. CI doesn't set them either. Copy
`backend/.env.example` to `backend/.env` only when you want to run the app against real
services, and delete any key lines you leave blank: today an empty `SME_ANTHROPIC_API_KEY=` or
`SME_STRIPE_API_KEY=` counts as set, so the paid-API tests run and fail.

## Making a change

1. **Branch** from `main`: `feature/issue-<N>-<short-slug>` or `fix/issue-<N>-<short-slug>`.
2. **Write the test first.** The codebase is built test-first. A bug fix comes with a test that
   fails without the fix.
3. **Don't mock infrastructure.** Database, Redis and filesystem tests run against the real
   thing (SQLite, or the compose services). Mock only third-party paid APIs.
4. **Keep the engine generic.** Nothing product-specific goes in engine code; it belongs in the
   Product record. Auto Author appears only as test-fixture data (PRD G7).
5. **Commit** with [Conventional Commits](https://www.conventionalcommits.org/):
   `feat(backend): …`, `fix(dashboard): …`, `docs: …`, `test: …`, `chore(deps): …`.
6. **Run the checks** locally before you push:

   ```bash
   # from the repository root
   (cd backend && uv run ruff check . && uv run black --check . \
     && uv run pytest -rs --cov=app --cov-report= && uv run coverage report --fail-under=0)
   (cd dashboard && npm run lint && npm run typecheck && npm run test)
   ```

## Pull requests

- Open the PR against `main` and fill in the template. Link the issue with `Closes #N`.
- **CI must be green.** It runs ruff, black, pytest with Postgres and Redis, and the coverage
  gate on the backend, and eslint, tsc and vitest on the dashboard.
- **Coverage is a ratchet.** The backend gate lives in `backend/pyproject.toml`
  (`fail_under`). Don't lower it to get green; add tests. Your local number reads lower than CI's
  because your machine skips more; CI is the number that counts.
- **Automated review.** Larger PRs from branches in this repository get an AI code review.
  Pull requests from forks don't get the repository's secrets, so they may get no automated
  review; a maintainer reviews them. Either way, every review comment needs a fix or a reply before merge.
- Keep PRs focused. One issue per PR is easiest to review.

## Issues

- Bugs: use the **Bug report** form, with steps to reproduce and what you expected.
- Ideas: use the **Feature request** form and say which problem it solves.
- Maintainers prefix triaged issue titles with a priority tag, `[PX.Y]` (priority X, sequence
  Y). You don't need to add one yourself.

## Where to find things

| You want to… | Look in |
|---|---|
| understand the product and its limits | `PRD.md` |
| see the architecture, data model and API split | `TECH_SPEC.md` |
| find the story behind a feature | `USER_STORIES.md`, and the closed issues it links |
| learn from past mistakes | `tasks/lessons.md` |
| run or deploy on a server | `infra/deploy/RUNBOOK.md`, `infra/deploy/SECRETS.md` |
