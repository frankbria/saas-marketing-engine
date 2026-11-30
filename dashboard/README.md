# SME Dashboard

Next.js (Nova theme — radix base, **gray** palette, **Hugeicons**, **Nunito Sans**) operator
dashboard for the SaaS Marketing Engine. Talks to the backend's **private** API
(`/api/private/*`). VPS-firewalled, no auth in v1 (NFR-1).

## Develop

```bash
npm install
npm run dev -- --hostname 127.0.0.1 --port 3010   # http://localhost:3010, loopback only
npm run test         # vitest
npm run test:coverage # vitest + v8 coverage over lib/ (reported in CI, not gated)
npm run typecheck    # tsc --noEmit
npm run lint         # eslint
npm run build        # production build
```

Use Node 24 (`.nvmrc` at repo root) so `package-lock.json` stays in sync with CI.

## Conventions (per project standard)

- Icons: **`@hugeicons/react`** only — never `lucide-react`.
- Font: Nunito Sans (sans), Geist Mono (mono). Base color: gray.
- shadcn/Nova components live in `components/ui/`; add via `npx shadcn@latest add <name>`.

Screens live under `app/products/`: the product list and onboarding form, and per product the
strategy review, channel setup, launch and QA checklists, funnel smoke test, content calendar,
spot-check queue, published content, manual crank and funnel metrics.
