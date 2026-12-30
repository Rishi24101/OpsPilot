# OpsPilot frontend

React 18, TypeScript, Vite and Tailwind CSS SPA for incident operations. This folder is the Phase 09 implementation in the existing repository.

## Standalone backend demo (Phase 10)

Run `powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\Start-Demo.ps1` from the repository root. This starts the FastAPI in-memory demo at `http://127.0.0.1:8000` and this frontend at `http://127.0.0.1:5173`. The script sets `VITE_DATA_MODE=backend-demo`, so the UI uses real HTTP routes for scenario injection, telemetry, investigation, knowledge, RCA, approval, simulated execution, recovery and reports. The **Failure scenarios** page appears only in this mode. All data is fictional and disappears when the backend restarts. See [standalone demo guide](../docs/standalone-demo.md).

`VITE_DATA_MODE=demo` remains the browser-only fixture mode. `VITE_DATA_MODE=api` remains the normal configured backend mode. Neither API mode silently uses fixtures. A visible Demo Mode label appears for both demo modes.

## Run without Docker

Use Node 22. Copy `.env.example` to `.env.local` and set `VITE_DATA_MODE=demo` for fictional in-memory data. On Windows PowerShell, run `npm.cmd` if `npm.ps1` is blocked. To keep npm downloads on D, use:

```powershell
cd D:\OpsPilot\frontend
npm.cmd ci --cache D:\OpsPilot\tmp\npm-cache --no-audit --no-fund
Copy-Item .env.example .env.local
# Set VITE_DATA_MODE=demo in .env.local
npm.cmd run dev
```

The app opens at `http://localhost:5173`. Demo login accepts any nonempty email/password and lets you preview `VIEWER`, `OPERATOR`, `SRE_LEAD` and `ADMIN`. A visible Demo Mode badge and footer label identify fictional data. Demo actions mutate only in-memory browser fixtures. Refreshing the page restores the original fixtures. No Docker or database is needed.

For API mode, set `VITE_DATA_MODE=api` (the default) and `VITE_API_BASE=/api/v1`. Vite proxies `/api` to `http://localhost:8000` during development. A deployed static site must proxy `/api/v1` to the backend or set `VITE_API_BASE` to its API origin with compatible CORS. API errors show error states; the app never switches to demo fixtures automatically.

## Architecture and contracts

- `src/api/types.ts`: typed backend resource shapes.
- `src/api/client.ts`: JSON client, RFC 7807 error messages, short-lived access token and single-use refresh rotation. Session values live in `sessionStorage`, not in source control. Logout clears local session; the current backend has no logout endpoint.
- `src/api/data.ts`: `Gateway` adapter for `/auth`, `/services`, `/incidents`, `/telemetry`, `/knowledge-base`, investigation, RCA, report and remediation endpoints. Raw file upload streams bytes to `/knowledge-base/documents/upload`.
- `src/api/demo.ts`: clearly labeled fictional fixtures and process-local mutations. `VITE_DATA_MODE=demo` is required.
- `src/App.tsx`: protected, code-split routes, navigation, global search, notifications, environment selector and theme.
- `src/pages/`: dashboard, incident list/detail, observability, topology, investigation, RCA, remediation, knowledge, reports and settings.

TanStack Query manages fetching, polling and invalidation. Investigation SSE uses an authenticated one-time ticket from `/auth/streaming-ticket` and the existing `/{run_id}/stream` route; displayed events are structured audit summaries. The topology uses an accessible SVG graph and the backend's dependency edges. Recharts renders telemetry and analytics.

Backend role checks remain authoritative. The UI hides controls based on role, requires explicit confirmation for state-changing actions, and displays plan hashes and citations. Production remediation remains disabled by the backend until a configured adapter exists. The frontend never renders private model reasoning or API keys.

The backend does not expose an organization-wide notification list, profile editing, organization editing, or separate detection timestamp. The notification center summarizes incidents, profile/organization settings are read-only, and MTTD is marked unavailable. Live API integration and browser tests against backend infrastructure remain to be verified when those services are available.

## Verify

```powershell
npm.cmd run typecheck
npm.cmd run lint
npm.cmd run test
npm.cmd run build
npm.cmd run test:e2e
```

For browser-only fixture Playwright tests, start the frontend with `VITE_DATA_MODE=demo` and run `npm.cmd run test:e2e` in another terminal. For the full HTTP pipeline, start both servers with `scripts\Start-Demo.ps1` and run `npm.cmd run test:e2e:backend` from `frontend` in another terminal. Both suites use the installed Microsoft Edge channel and write artifacts under `D:\OpsPilot\tmp\frontend-playwright`.

Vitest covers graph traversal, token refresh, incident search and approval confirmation. The browser fixture suite covers demo login, investigation/RCA, plan approval, knowledge search/upload, telemetry, topology and report viewing. The backend demo suite covers the full failure-to-recovery path through HTTP. Browser binaries are not downloaded by `npm ci`; run Playwright only after a browser is available, keeping `PLAYWRIGHT_BROWSERS_PATH` on D if installing one later.
