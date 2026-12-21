# Rosette — AI Electric Socket Planner

Application vision/text and feedback triage default to `gpt-6-luna` on the
existing personal-agents Azure account, with reasoning disabled. Feedback triage
keeps its 300-token output ceiling.

All five application completions use `api/src/utils/openaiRequest.ts`: always
send `max_completion_tokens`, preserve each call's temperature, and include
`reasoning_effort: "none"` only for the exact runtime deployment `gpt-6-luna`.
Keep API version `2024-10-21`. Existing deployment overrides remain compatible
until the orchestrator flips `AZURE_OPENAI_DEPLOYMENT` after deployment.
The specification is written and translated in parallel parts
(`api/src/utils/specification.ts`), because the SWA managed API cuts a request
off at 45 s and one luna call for the whole document took 40-58 s.
`generate-description` returns the English document; the client then calls
`translate-description`. Each part fails loudly if it comes back empty or
truncated, so a socket can never silently disappear.
Azure counts every request's prompt plus its token ceiling against the
deployment's tokens-per-minute quota as it arrives, and the parts run at once.
So each ceiling is sized to its part (at most 4,000), only the section-2 parts
get socket geometry, and data is sent as compact JSON. One description reserves
about 47k tokens (measured), so `gpt-6-luna` (150k TPM) fits about three a
minute; `tests/descriptionSpec.test.ts` fails above 60k. `gpt-4o` (10k TPM)
answers 429, so rolling back to `gpt-4o` also needs this split reverted.

## Diagram maintenance

Update the [solution flow](README.md#solution-flow) in the same PR when a depicted
trigger, decision, handoff, store or outcome changes. Check its source links and
preview the diagram. An internal refactor that changes neither needs no redraw.

## Overview

AI-powered tool for planning electrical socket placement in Baltic properties, using gpt-6-luna vision for floor plan analysis and country-specific electrical standards (Latvia, Lithuania, Estonia).

## Tech Stack

- **Frontend**: React 19, TypeScript, Vite 8
- **Backend**: Azure Functions (Node.js 20, TypeScript)
- **AI**: Azure OpenAI gpt-6-luna (vision + text)
- **Storage**: Azure Blob Storage (uploads), Azure Table Storage (feedback, login tracking)
- **Auth**: Azure SWA built-in Google OAuth
- **Hosting**: Azure Static Web Apps

## Project Structure

```text
rosette/
├── src/                      # React frontend
│   ├── App.tsx               # Multi-step wizard (upload → analyze → calculate)
│   ├── api.ts                # API client with timeout handling
│   ├── planGenerator.ts      # SVG floor plan / circuit diagram generation
│   └── index.css             # Light theme styles
├── api/                      # Azure Functions backend
│   ├── src/functions/
│   │   ├── analyze.ts        # Floor plan analysis via gpt-6-luna vision
│   │   ├── upload.ts         # File upload to Blob Storage
│   │   ├── calculate.ts      # Socket placement calculation
│   │   ├── generateDescription.ts  # English specification (parallel parts)
│   │   ├── translateDescription.ts # Local-language translation (parallel chunks)
│   │   ├── standards.ts      # Electrical standards API
│   │   ├── feedback.ts       # Feedback to Table Storage
│   │   └── logLogin.ts       # Login tracking
│   ├── src/utils/specification.ts  # Spec prompts, part planning, chunking
│   └── src/standardsData.ts  # Auto-generated standards (LV/LT/EE)
├── standards/                # Country electrical standards (Markdown)
│   ├── lv.md                 # Latvia — LBN 261-23
│   ├── lt.md                 # Lithuania — STR 2.09.02:2005
│   └── ee.md                 # Estonia — EVS-HD 60364
└── staticwebapp.config.json  # SWA routing & auth config
```

## Coding Standards

- Canonical design brief: [`.impeccable.md`](.impeccable.md). The owner chose **A — Planning studio** on 2026-09-21. Preserve the original concepts as exploration history.
- UI PRs require source-bound evidence and independent review; see [`docs/design-evidence/README.md`](docs/design-evidence/README.md). The existing quality job enforces the gate on relevant PRs, not after squash on `main`. Manual validation artifacts are not approval to merge.

- TypeScript strict mode enabled
- All API functions return proper HTTP status codes (400, 413, 500)
- Input validation: check required fields, enforce size limits
- Use `console.warn` / `console.error` — no `console.log` in production
- Frontend uses timeout wrapper (`withTimeout`) for AI API calls (90s default)
- Git-ignored: `.env`, `dist/`, `api/dist/`, `node_modules/`

## Environment

- Azure subscription: Visual Studio Enterprise
- Azure region: northeurope
- GitHub: samoletovs/rosette (private)
- Push to `main` branch
- Config template: `.env.example`

## Commands

```bash
npm run dev        # Start Vite dev server
npm run build      # TypeScript check + Vite build
npm run lint       # ESLint
npm run format     # Prettier
npm test           # Run unit tests with external services mocked
```

CI runs the unit suite both before and after `npm ci --prefix api`. Keep external
SDK aliases in `vitest.config.ts` consistent: test files and API modules must use
the same mock even when `api/node_modules` is present.

## Deployment

- Push to `main` triggers GitHub Actions → Azure SWA deploy
- PR preview cleanup and ordinary manual validation have separate concurrency
  groups from production. Runs queue without replacement (`queue: max`, at most
  100 waiting runs) so a later no-op completion cannot lose a merged PR's delivery.
- API builds separately in `api/` folder
- Manual CI dispatch without `delivery_pr` validates lint, types, both test
  dependency layouts, and both builds; it never deploys and has a separate
  concurrency group so it cannot displace a queued production deployment.
- Exception: a default-branch dispatch with `delivery_pr` explicitly recovers an
  already merged PR's production delivery. The trusted merge-workflow completion
  path uses the same checks automatically when `GITHUB_TOKEN` suppressed push
  events. Both paths pin and recheck the current default source, then close only
  the confirmed merged preview. Ordinary manual validation remains nondeploying.
- Preview cleanup passes verified full PR metadata explicitly to the official
  SWA client's `close --event`; reserved GitHub event variables are not overridden.
- `scripts/merged-pr-delivery.py` and `tests/test_merged_pr_delivery.py` are shared
  governance copies; keep their policy and regression tests synchronized.
- Production Telegram alerts read the original guard's structured comparison,
  not a later branch read. Obsolete-source refusals still fail the run and block
  upload. Their warning says that newer delivery is **not verified** and asks
  the owner to check or recover it. Missing successor evidence never becomes a
  success claim. The warning is immediate; it does not hold the production
  queue while waiting for the next run.
- The notification action uses an immutable same-repository reference so Actions
  downloads it before checkout. Keep its workflow pin synchronized with its code;
  `tests/test_deployment_notification.py` verifies this. The action sends once,
  reports successful uploads separately from follow-up failures, and makes
  missing secrets or rejected Telegram sends fail visibly. Notification failure
  does not prevent landing-page synchronization after a successful upload.
- `.github/actions/deployment-notification/ops_message.py` is an unchanged shared
  sender from `samoletovs/nauroLabs-github` commit
  `9673abaf661a66b20a8174dbf6882c66fcf62992`
  (SHA-256 `68966d029c9a3bbbe3cfd0c8fce7c2c1973498ad1c34583191689e948b56ce57`).
  Keep this copy synchronized, not locally forked.
