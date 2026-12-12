# rosette

rosette is an experimental electrical-socket planner for Baltic residential
properties.

## Solution flow

Room detection produces a draft. The user's confirmed placements determine
what appears on the plan; the export is a planning aid, not installation approval.

```mermaid
flowchart TD
    Upload["Upload a floor-plan image"] --> Detect["Detect rooms and openings"]
    Detect --> Review["Review rooms and confirm socket positions"]
    Review --> Calc["Calculate the layout and circuits for the selected country"]
    Calc --> Draw["Draw the preliminary plan"]
    Draw --> Export["Review or export for a qualified professional"]
```

Follow the [review and calculation steps](src/App.tsx), [diagram generator](src/planGenerator.ts)
and [PDF export](src/pdfExport.ts).

## Research question

rosette tests the NauroLabs question **"Where's the AI-human boundary?"** It
asks whether vision analysis plus country-specific rules can automate the first
planning pass normally performed by a licensed professional, while leaving
verification and installation to qualified people.

## What it does

- Accepts a floor-plan image and identifies rooms, doors, and walls.
- Applies encoded Latvian, Lithuanian, or Estonian placement guidance.
- Generates an SVG placement and circuit diagram.
- Exports plans and collects product feedback.

Generated plans are preliminary planning aids. They do not replace a licensed
electrician or site-specific compliance review.

## Stack

- React 19, TypeScript, and Vite
- Azure Functions (Node.js 20)
- Azure OpenAI vision and text models
- Azure Blob Storage and Table Storage
- Azure Static Web Apps

## Run locally

Use Node.js 22 (22.13.0 or later) for frontend development and CI, meeting
ESLint's minimum version. Vitest 5 no longer supports Node.js 20; the hosted
API runtime is configured separately.

```powershell
npm install
Copy-Item .env.example .env
Push-Location api
npm install
npm run build
Pop-Location
npm run dev
```

Before submitting a change:

```powershell
npm run lint
npm test -- --coverage
npm run build
```

Unit tests mock external services and support both root-only dependencies and a
full install including `api/node_modules`. CI tests both layouts. SDK aliases in
`vitest.config.ts` keep API imports and test mocks on the same module regardless
of where the real SDK is installed.

## Status

**Active research experiment.** Floor-plan analysis, standards lookup,
placement generation, export, feedback, and rate-limiting foundations are
implemented. Outputs still require professional review.

## License

MIT
