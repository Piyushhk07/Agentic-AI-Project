# Recovery Operations Dashboard (`Task 1.6.3`)

## Architecture
- **Framework:** React 18 + TypeScript (`strict: true`) + Vite + Tailwind CSS + Lucide Icons
- **API Client:** Centralized `apiFetch` in `src/api/client.ts` and domain endpoints in `src/api/dashboard.ts` proxied via `/api/v1` to FastAPI (`http://127.0.0.1:8000`).
- **Safety Invariants:**
  - Read-only shadow prediction display (threshold `0.58`, never presented as confirmed failures).
  - Human approval confirmation dialogs with `HIGH`-risk warnings and `CRITICAL` blocking.
  - Execution kill switch (`recovery_execution_enabled`) and `autonomous_execution_enabled` are read from backend config; the UI cannot override them.
  - Dry-run results are explicitly labeled as non-executed.

## Windows Setup & Run Commands
```powershell
# 1. Start backend API (from repo root)
.\.venv\Scripts\uvicorn.exe app.main:app --app-dir backend --reload --port 8000

# 2. Start frontend dev server (from frontend/)
cd frontend
npm install
npm run dev
```

## Verification Commands
```powershell
cd frontend
npm run lint
npm run build
npm test
```

## Known Limitations
- Mutation Ledger list view omits full `prior_state`/`resulting_state` JSONB snapshots by design.
- Execution kill switch is read-only from the UI; toggling requires backend environment configuration.

