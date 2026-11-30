# Security policy

## Supported versions

SME is pre-1.0. Only the latest commit on `main` gets security fixes.

## Reporting a vulnerability

**Please don't report security problems in public issues, discussions or pull requests.**

Report them privately through GitHub:
[**Report a vulnerability**](https://github.com/frankbria/saas-marketing-engine/security/advisories/new)
(the *Security* tab → *Report a vulnerability*).

Please include:

- what an attacker could do, and what they'd need first (network access, a credential, etc.)
- the affected file, endpoint or version (commit SHA)
- steps or a proof of concept to reproduce it

You'll get an acknowledgement within a week. Once a fix is ready we'll publish an advisory and
credit you, unless you'd rather stay anonymous.

## What's in scope

SME's security model is narrower than a typical web app's, on purpose. Read it before reporting:

- **The private API (`/api/private/*`) and the dashboard have no authentication in v1.** They
  are meant to listen on loopback only, behind a firewall (PRD NFR-1, `infra/deploy/PORTS.md`).
  "The private API has no auth" is a known design choice, not a vulnerability. A way to reach
  it from the internet in the documented deployment *is* one.
- **The public funnel API** (`/api/funnel/*`, `/api/stripe/webhook`) is internet-facing. Bugs in
  its input validation, rate limiting, CORS, or Stripe signature checks are in scope.
- **The credentials vault** (Fernet-encrypted channel credentials) and anything that could leak
  stored API keys or OAuth tokens are in scope.
- **Generated landing sites** (`site-template/`) are in scope, e.g. injection from product data
  into the generated HTML.
- Problems in third-party dependencies belong upstream. If SME uses a dependency in a way that
  makes it exploitable, tell us.
