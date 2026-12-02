# NOVA — Master Implementation Plan

This working plan turns your 10-phase roadmap into concrete deliverables, grounded in NOVA's current codebase and your locked-in architecture choices.

## Locked-In Architecture Decisions

| Area | Decision | Key Security / Design Implication |
| :--- | :--- | :--- |
| **Remote & Phone Access** | **Tailscale** (+ `tailscale serve` HTTPS) | Automatic TLS certs for PWA + WebAuthn; use Tailscale ACLs to isolate NOVA from shared tailnet peers (e.g., Minecraft friends). |
| **IoT (ESP32 Lamp)** | **Local Wi-Fi** (LAN) | Communicate over an allowlisted private LAN IP/hostname with a device auth token; works even when the AI brain is offline. |
| **Client & Biometrics** | **Installable PWA** (HTML5/CSS3/Vanilla JS) | Served by FastAPI over `localhost` / Tailscale HTTPS; supports Windows Hello (PC) + phone biometrics via WebAuthn + password fallback. |
| **Availability Mode** | **Degraded Brain Mode** | Fail fast at startup on security/DB misconfiguration; keep liveness independent of database readiness and AI configuration/quota state. |
| **Database** | **PostgreSQL + Alembic** | Single source of truth for auth, rate limits, quotas, conversations, memories, permissions, and audit logs. |

---

## Phase 1 — Secure Backend Foundation

> **Current Reality Check:** Rate limiting, Argon2 + dummy hash, advisory-locked AI quota reservations, structured logging, request correlation, host/CORS enforcement, database startup checks, and separated liveness/readiness are implemented. PostgreSQL integration and migration-schema verification remain unverified pending an explicitly confirmed disposable test database.

### 1.1 Configuration Hardening
- [x] Harden [config.py](../backend/app/core/config.py):
  - Reject weak/whitespace/placeholder values for `AUTH_RATE_LIMIT_HASH_KEY` and placeholder `DATABASE_URL` passwords (e.g., `your_password` from [.env.example](../.env.example)).
  - Enforce PostgreSQL scheme validation on `DATABASE_URL`.
  - Add `TRUSTED_PROXIES`, `CORS_ORIGINS`, `ALLOWED_HOSTS`, and `SECURE_COOKIES` settings (for Tailscale Serve reverse proxying).
  - Add `is_ai_configured()` helper so missing `GROQ_API_KEY` / `GEMINI_API_KEY` enters **degraded mode** instead of crashing startup.
- [x] Keep `/health` in [main.py](../backend/app/main.py) as database-independent liveness; expose database readiness and separate AI configuration/local quota/provider-reachability fields from `/api/v1/health/ready` without contacting paid providers.
- [x] Add `pytest` coverage for valid/invalid settings, production rules, and degraded-mode detection.

### 1.2–1.8 Remaining Backend Audit & Cleanup
- [x] **Auth & Proxy IP ([auth.py](../backend/app/api/routes/auth.py), [dependencies.py](../backend/app/core/dependencies.py)):** Only read `X-Forwarded-For` when `request.client.host` is in `TRUSTED_PROXIES` (e.g., `127.0.0.1` for Tailscale Serve); add explicit `try/except/rollback` parity to `/logout`.
- [x] **AI Quota & Orchestrator ([usage_manager.py](../backend/app/services/ai/usage_manager.py), [orchestrator.py](../backend/app/services/ai/orchestrator.py)):**
  - Align `AIQuotaReservation.created_at` timestamps with the query clock (`now`) to eliminate app-vs-DB clock skew.
  - Log safe provider failure metadata (`exception_type`, `provider`, `reservation_id`) when LLM calls fail.
  - Guard against empty `response.choices` in [groq.py](../backend/app/services/ai/groq.py) and show active model for all providers in [cli.py](../backend/app/cli.py).
  - Clean up stale "Groq only" docstring in `usage_manager.py`.
- [x] **1.9 Documentation:** Update [README.md](../README.md), [.env.example](../.env.example), and this plan for PostgreSQL, explicit host/CORS configuration, health semantics, provider timeouts, and test database protections.
- [x] **Startup & network boundaries:** enforce configured `ALLOWED_HOSTS` and exact `CORS_ORIGINS`; require bounded PostgreSQL connectivity at startup without automatic migrations.
- [x] **Provider and quota status:** use configurable bounded Groq/Gemini timeouts (60/90 second defaults), disable retries, retain ambiguous quota reservations, and keep provider reachability unknown until a real request.
- [x] **Login rate-limit maintenance:** provide a one-shot bounded cleanup command; no scheduler is started by the app.
- [x] **Test database protection:** require an explicit `NOVA_ALLOW_DESTRUCTIVE_TEST_DATABASE=1` opt-in plus a separate PostgreSQL database whose name contains `test` before schema/data-changing integration tests.

**Milestone Exit:** Safe targeted unit suites pass. PostgreSQL integration and migration-schema tests still require execution against a user-confirmed disposable database before Phase 1 can be considered fully verified. Degraded mode boots without AI keys; insecure host/CORS/configuration fails closed.

---

## Phase 2 — Identity, Personalization & Degraded Command Routing

**Goal:** Move from stateless single-turn prompts to authenticated multi-turn conversations with owner identity, prompt budgeting, and deterministic brain-offline fallback.

| Task | Deliverable | Safety / Engineering Notes |
| :--- | :--- | :--- |
| **2.1–2.3 Identity & Personality** | `assistant_profiles` & `instructions` tables | Store NOVA's configurable name, tone, and owner-defined instructions in PostgreSQL. |
| **2.4–2.5 Conversations & Context** | `conversations`, `messages` tables + `/api/v1/chat` | Protected by `get_current_user`; enforces Pydantic max prompt length. |
| **2.6 Instruction Priority** | Layered prompt builder service | Strict order: **1. Immutable System Safety Rules → 2. Owner Instructions → 3. Delimited Memory/Context → 4. User Request**. |
| **Token Budgeting** | Updated estimator + sliding window | Replace `1 byte = 1 token` in `orchestrator.py` with `ceil(bytes / 3) + 32` (or `tiktoken`), cap prompt assembly at ~50–60% of `TPM_LIMIT`, and summarize older turns. |
| **Brain-Offline Router** | Deterministic pre-LLM command dispatcher | Handles status checks, `/kill`, and basic non-AI commands even when `brain_available=false` or quota is exhausted, clearly informing the user when the AI brain is unavailable. |

---

## Phase 3 — NOVA Long-Term Memory

**Goal:** Persistent, searchable memory across conversations with strict privacy boundaries and full owner control.

- **3.1–3.2 Memory Taxonomy & Storage:**
  - Create `memories` table distinguishing `fact`, `preference`, `project`, `ephemeral`, and `sensitive` records, plus `importance`, `pinned`, `expires_at`, and `is_active` flags.
  - Start with PostgreSQL full-text search (`tsvector` + GIN index) + category/importance ranking before introducing `pgvector` embeddings.
- **3.3–3.6 Retrieval, Updates & Controls:**
  - Retrieve only top-K relevant memories within a fixed token budget (e.g., ~400–600 tokens) and inject them inside explicit data delimiters (`<memory_context>...</memory_context>`), never as raw system instructions.
  - API endpoints to view, search, edit, pin, expire, and delete memories, plus a per-chat **Incognito / No-Memory** toggle.
- **3.7–3.8 Protection & Lifecycle:**
  - Pre-persist secret/PII scrubber (blocks API keys, passwords, bearer tokens from being saved as memories).
  - Confirmation/undo flow before overwriting existing high-importance owner facts.

---

## Phase 4 — Backend Security & Permission Engine

**Goal:** Central authorization layer so NOVA can *propose* actions without ever being able to *approve* or *escalate* its own permissions.

> [!IMPORTANT]
> **Core Invariant:** The LLM never touches execution directly and can never generate, approve, or modify its own authorization tokens.

- **4.1–4.3 Policy Engine & Risk Classification:**
  - Central `PermissionRegistry` and `PolicyEngine` classifying every action:
    - **Tier 0 (Auto-allow, Read-only):** Time, system/brain health, reading allowlisted info.
    - **Tier 1 (Session / Low-risk):** Toggling the ESP32 lamp, opening an allowlisted desktop app.
    - **Tier 2 (Confirm each time):** Creating/modifying files in the NOVA sandbox, closing apps.
    - **Tier 3 (Fresh Step-Up Auth Required):** Deleting files, external network actions, GUI automation steps.
- **4.4–4.5 Action-Specific Authorization & Step-Up Auth:**
  - Pending-action model (`pending_tool_actions`): stores `tool_name`, SHA-256 hash of exact canonical parameters, `risk_tier`, `expires_at` (short TTL, single-use).
  - **WebAuthn (Passkeys / Windows Hello / Phone Biometrics)** + password fallback endpoint (`POST /api/v1/auth/step-up`) to approve Tier 2/3 actions bound to that exact `action_id` and parameter hash.
- **4.6–4.8 Owner Controls, Audit Trail & Emergency Kill Switch:**
  - Immutable `audit_logs` table recording every proposed, approved, denied, executed, and failed action.
  - **Plugin Permission Grants:** Each discovered plugin declares required permissions in its manifest; the owner must explicitly review and grant them before the plugin can be enabled.
  - **Complete Shutdown Kill Switch:** An authenticated endpoint + CLI/hotkey (`POST /api/v1/system/emergency-shutdown`) that sets an `emergency_halted` state, revokes all pending approvals, terminates any running tool subprocesses, and cleanly shuts down the server.

---

## Phase 5 — Drop-In Plugin & Tool Engine (+ ESP32 Lamp)

**Goal:** Give NOVA an extensible `plugins/` directory where capabilities can be added/removed as self-contained folders and managed safely from UI Settings.

### 5.1–5.2 Drop-In `plugins/` Folder & Manifest System
- **Folder Layout:** Top-level `plugins/<plugin_id>/` directory at the project root (e.g., `plugins/esp32_lamp/`), containing:
  - `manifest.json` (`id`, `name`, `version`, `description`, `entry_point`, `declared_permissions`, `default_risk_tiers`, `config_schema`, `deterministic_commands`)
  - `plugin.py` (implements a shared `NovaPlugin` interface with typed Pydantic tool schemas, optional degraded-mode commands, and `health_check()`).
- **Safe Discovery (Default-Disabled):** Scanning `plugins/` only reads `manifest.json` metadata—it **never** auto-imports or executes newly dropped Python code until the owner enables the plugin and approves its permissions.
- **Graceful Removal:** Deleting a plugin folder manually marks it `missing` in the database without crashing NOVA's startup. Removing a plugin from UI Settings disables it, revokes its tools/permissions, and (with Tier 3 step-up confirmation + strict `Path.resolve().is_relative_to(PLUGINS_DIR)` check) can remove its folder.

### 5.3–5.7 Execution Engine, Limits & History
- Typed Pydantic input/output validation for every plugin tool (no arbitrary `shell=True`).
- Every plugin tool call is gated by Phase 4's `PolicyEngine.authorize(...)`, receives only its own scoped plugin config/secrets (never core DB/auth/AI keys), and runs under strict timeouts and cancellation.
- `tool_executions` and `installed_plugins` tables track plugin state (`disabled`, `enabled`, `missing`, `error`) and action history (`queued`, `running`, `completed`, `failed`, `cancelled`, `timed_out`).

### First Built-In Plugin — `plugins/esp32_lamp/` (Wi-Fi)
- Config/allowlist for the ESP32's local LAN IP/hostname + shared device secret (configured via UI Settings).
- Typed tools: `lamp_get_status()`, `lamp_set_power(on: bool)`, `lamp_set_brightness(level: int)`.
- Registered in Phase 2's **deterministic router** as well as the LLM tool list, so `"turn on lamp"` works even when the AI brain is offline.

---

## Phase 6 — Windows Desktop Integration (`plugins/windows_desktop/`)

**Goal:** Progressive, sandboxed Windows control implemented as modular plugin capabilities governed by the Phase 4 Policy Engine.

1. **System & Process Awareness (Tier 0):** Read CPU/RAM/battery status and list running apps.
2. **Allowlisted App Control (Tier 1/2):** Map logical app IDs (e.g., `"vscode"`, `"notepad"`, `"spotify"`) to verified executable paths—never pass unvalidated LLM strings to `subprocess`.
3. **Sandboxed File Management (Tier 1–3):** Restrict file tools using `Path.resolve().is_relative_to(ALLOWED_ROOT)` to block `../` traversal and protect `.env`, credentials, and system directories.
4. **Supported App Interfaces (Tier 2):** Structured integrations (CLI flags/COM/APIs) for specific approved apps.
5. **GUI Automation (Tier 3 — Strictest Guardrails):**
   - Explicitly **blocked when the Windows desktop is locked** (e.g., remote phone commands while PC is at the lock screen fail safely rather than clicking blindly).
   - Requires fresh step-up approval, bounded step count/timeout, and an instant physical/UI abort path.

---

## Phase 7 — Voice & Real-Time Interaction

**Goal:** Natural hands-free interaction without weakening security.

- **7.1–7.4 STT, TTS, Wake Word & Conversation Control:**
  - Start with browser/local STT (e.g., Web Speech API or local `faster-whisper`) and local/fast TTS, supporting push-to-talk first before adding always-on wake word and interruption handling.
- **7.5–7.6 Voice Safety Rule:**
  - Voice input is treated as **untrusted transcription**, never as biometric authentication by itself.
  - Tier 2/3 actions triggered by voice must pause and prompt for explicit UI/WebAuthn/password confirmation on your PC or phone before executing.

---

## Phase 8 — Intelligence & Advanced Capabilities (Built as Plugins)

**Goal:** Higher-level workflows packaged as modular plugins on top of Phases 3–6.

- Document ingestion & Q&A plugin (sandboxed parser with file-size/type limits).
- Web research plugin with SSRF protection (blocking private/loopback/Tailscale IPs like `127.0.0.1`, `169.254.x.x`, `100.x.x.x`, and `192.168.x.x` from outbound web fetches!).
- Multi-step task planner & scheduler/reminders plugin (every scheduled or multi-step action pre-checked against Phase 4 policies; background jobs fail closed on shutdown).
- Scoped external integration plugins (email/calendar via least-privilege OAuth tokens).

---

## Phase 9 — Installable PWA & User Experience

**Goal:** Polish the single web codebase into a responsive desktop + mobile app over Tailscale HTTPS.

- **Structure Fix:** Reorganize `frontend/` into `frontend/css/`, `frontend/js/`, `frontend/assets/`, `index.html`, `manifest.json`, and `sw.js`, served by FastAPI (`StaticFiles`).
- **Frontend Security:**
  - Strict Content Security Policy (CSP), zero raw `innerHTML` for LLM output (escape text or sanitize Markdown via DOMPurify).
  - Migrate web UI auth to `HttpOnly`, `SameSite=Lax`, `Secure` cookies (with CSRF protection) + **WebAuthn** registration/login/step-up UI.
- **Core Panels (built strictly around live backend endpoints):**
  - Login & WebAuthn Biometric Challenge modal
  - Chat & Voice Console (with clear `Brain Online / Offline` indicator)
  - **UI Settings → Plugins Manager:** Rescan `plugins/` folder, inspect manifest & declared permissions, enable/disable plugins, edit per-plugin settings (e.g., ESP32 lamp IP/token), and safely remove plugins (with Tier 3 step-up confirmation).
  - ESP32 Lamp & Quick Controls widget (works in degraded mode)
  - Pending Approvals & Emergency Complete-Shutdown button
  - Memory Manager & Audit Log viewer

---

## Phase 10 — Reliability, Privacy & Controlled Autonomy

**Goal:** Harden NOVA for daily unattended use.

- Optional subprocess/process-level isolation for third-party or untrusted plugins (JSON-RPC/stdio IPC so plugins cannot access core memory/secrets).
- Automated adversarial & prompt-injection test suite (testing memory poisoning, path traversal, SSRF, and permission bypass attempts).
- Encrypted PostgreSQL backup/restore scripts and migration rollback drills.
- Encryption-at-rest for sensitive memory/config fields and periodic permission review prompts.
- Watchdog limits for long-running tasks and signed/tagged release milestones.
