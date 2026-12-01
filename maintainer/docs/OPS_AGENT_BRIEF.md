# Agent brief: STOLT maintainer — coverage & ops

Hand this file to your coding agent as its first instruction. It covers the four "ops" tasks (fork issues
#1–#4 on `squliyev/stolt`) so the agent doesn't have to rediscover the codebase. Verified against branch
`maintainer` on 2026-12-01; if something here disagrees with the code, the code wins — say so in your PR.

## 1. Context

STOLT = *SciLifeLab Agent ToolKit*: one MCP server (`MCP/<svc>/server.py`) + one Agent Skill
(`skills/<svc>/SKILL.md`) per SciLifeLab service, optional eval questions in `eval/<svc>.csv`.
The **maintainer** (`maintainer/`) keeps every service working as upstream APIs change:

```
discover → learn (AI, rare) → check (no AI, every run) → repair (AI) → gate (no AI) → draft PR
```

- **check** layers: `contract` (server/skill conventions), `skill` (SKILL.md tool names exist + code blocks
  run), `shape` (learned tool calls: response keys/types vs baseline), `eval` (learned assertions; `approx`
  defaults to 2 % relative tolerance), `builtin` (optional service self-tests).
- Status per service = worst finding: `GREEN` (`ok`/`skip`) · `STALE` (data drift, out of date, not learned) ·
  `BROKEN` (schema/code broke) · `UNREACHABLE` (upstream down / rate-limited; never repaired).
  Caveat: the three newest servers wrap upstream HTTP errors without the status code, so an upstream outage
  there can show as BROKEN — read the evidence before calling it a code bug.
- Modes: `--mode live` (real APIs) · `--mode record` (live + save fixtures) · `--mode replay` (fixtures only,
  no network). Replay is offline but not timeless: contract checks eval `checked_on` against today (30 days),
  and funcoup's client keeps its own 7-day cache in your home dir.
- Fixtures: `maintainer/fixtures/<svc>/` (full upstream bodies, base64). Baselines: `maintainer/baselines/<svc>/`.
- `check` exit codes: `0` GREEN · `1` STALE/UNREACHABLE · `2` BROKEN · `3` usage error. A crash (e.g. can't
  write `--json`) also exits non-zero without a report — never infer status from the exit code alone.
- Full design: `maintainer/README.md`.

## 2. Setup

Use **Python 3.12** and **fastmcp 4.2.6–<5** (the newest servers require `fastmcp>=4.2.6`; `app/` needs ≥3.11):

```bash
git clone https://github.com/squliyev/stolt && cd stolt
git checkout maintainer && git checkout -b maintainer-ops
alias mt='uv run --python 3.12 --with "fastmcp>=4.2.6,<5" python -m'
mt maintainer.check --mode replay           # ~30 s, offline; first run downloads deps
```
Expected on 2026-12-01: 8 services GREEN; `bioimage-model-zoo`, `metabolic-atlas`, `scilifelab-serve`,
`funcoup` STALE — "not learned yet" (shape + eval), and the first three also `contract/__main__ transport`
(a real finding, task 4). Overall STALE, exit 1. Log lines like `Error calling tool 'get_model'` are the
contract layer's deliberate bad-argument calls, not failures.

## 3. Rules (hard)

- Work on `maintainer-ops`; open PRs into **`maintainer`** (not `main`).
- **Allowed changes** for these tasks only:
  `maintainer/baselines/{bioimage-model-zoo,metabolic-atlas,scilifelab-serve,funcoup}/`,
  `maintainer/fixtures/{same four}/`, `.github/workflows/maintainer.yml`, `app/server.py`, `app/index.html`,
  `maintainer/docs/findings-draft.md`. Ask @squliyev in the PR before touching anything else (other baselines,
  any `maintainer/*.py`, `maintainer/layers/`, `maintainer/sitecustom/`, `maintainer/drift/`, tests, other
  docs, and anything under `MCP/` or `skills/` — those belong to other teams).
- Never commit secrets, `.env`, `maintainer/report/*` (generated), `*.rejected.json`, or `__pycache__`.
- No new dependencies beyond stdlib + `fastmcp`.
- Be gentle with live APIs (Figshare returns 403 after ~250 fast requests): record once, iterate in replay;
  no retry loops.
- Before every PR: `mt maintainer.check --mode replay` → explain every non-GREEN in the PR description.
- Commit style: plain messages prefixed `maintainer:`; no AI co-author trailers.

## 4. Tasks

### Task 1 — Learn the 4 new services (issue #1)

```bash
git status                      # start clean
mt maintainer.learn -s metabolic-atlas
mt maintainer.learn -s bioimage-model-zoo
mt maintainer.learn -s scilifelab-serve
mt maintainer.learn -s funcoup
git status && git diff --stat   # review EVERYTHING it changed
```

How learn works and what to watch:
- It starts a nested Copilot agent: `copilot -p … --allow-all` **in this checkout** (transcript in
  `maintainer/report/`). Its file limits are prompt instructions, not enforced — run it in your own clone and
  review the full diff afterwards. Copilot auth must work inside your agent's shell (a `GH_TOKEN`/`GITHUB_TOKEN`
  in the env can override your login).
- The agent writes `baselines/<svc>/calls.json` (2–5 cheap tool calls) and `eval.json` (one assertion per eval
  CSV row; `[]` if the service has no eval CSV — don't invent one). Then learn records fixtures, shapes and
  `skill_blocks.json` live and re-checks in replay.
- On a handled failure it restores the five baseline files and exits non-zero; agent output may be kept as
  `*.rejected.json`. **Fixtures it recorded are NOT rolled back**: on failure run
  `git checkout -- maintainer/fixtures/<svc> && git clean -fd maintainer/fixtures/<svc>` before retrying.
  An interrupted run (Ctrl-C, crash) can leave partial changes — same cleanup.
- To re-record a hand-corrected `calls.json`/`eval.json` without AI: `mt maintainer.learn -s <svc> --no-agent --force`
  (without `--force` an unchanged service is a no-op).
- **funcoup**: funcoup.org was timing out on 1 Dec, and its normal calls take 15–100 s while the skill layer
  allows 30 s per code block, so learning may fail even when the site is up. Don't work around it (no disabling
  checks, no edits to its code); leave it unlearned (it stays STALE "not learned yet") and say so in the PR.
- **Fixture size**: target < ~1 MB per service (`du -sh maintainer/fixtures/<svc>`). Small `limit`s don't always
  help — e.g. bioimage-model-zoo downloads the whole collection and filters locally. Never truncate fixtures or
  drop checks to hit the target; explain unavoidable size in the PR.
- **Done when** each learned service is GREEN in replay except the known `contract/__main__ transport`
  finding (so it is STALE for that reason only); commit only that service's `baselines/` + `fixtures/`.

### Task 2 — Nightly check, GitHub Action (issue #2)

Create `.github/workflows/maintainer.yml`.

**Important:** GitHub runs `schedule` and `workflow_dispatch` workflows only from the repo's **default branch**
(`main` on the fork, and later on Long's repo). On `maintainer-ops` it can only be exercised with a `push` /
`pull_request` trigger. So: include `schedule` (cron `"0 2 * * *"`) + `workflow_dispatch` for later, add
`push: branches: [maintainer-ops]` for testing, and note in the PR that nightly runs start once this reaches the
default branch. Don't change the default branch or merge into `main` yourself.

Job (ubuntu-latest, `timeout-minutes: 20`, `concurrency: maintainer-nightly`):
1. checkout → `astral-sh/setup-uv` → pin Python 3.12.
2. **Replay** (regression reference): `uv run --python 3.12 --with "fastmcp>=4.2.6,<5" python -m maintainer.check --mode replay --json replay.json`
3. **Live** (once, no retries): same with `--mode live --json live.json`. Capture each exit code without
   `set -e` stopping later steps.
4. Write both tables to `$GITHUB_STEP_SUMMARY`; upload both JSON files as artifacts (`if: always()`).
5. Final policy step: a run counts only if its JSON exists, parses, and has `overall`. Missing/invalid report,
   timeout, or exit code outside 0–2 → fail (infrastructure). `overall == "BROKEN"` → fail.
   `STALE`/`UNREACHABLE` → `::warning::`, pass.
- No AI, no repair, no secrets. `permissions: contents: read`.
- Optional stretch: on BROKEN create/update ONE issue "maintainer: nightly check BROKEN" with the table
  (`permissions: {contents: read, issues: write}`, `GH_TOKEN: ${{ github.token }}`, `gh issue … -R ${{ github.repository }}`).
  Close it only when the previously BROKEN findings are `ok` again — not merely when overall turns GREEN
  (known STALE findings keep overall STALE) and not when they vanish/skip/turn unreachable.
- **Done when** a push-triggered run on `maintainer-ops` shows both tables in the summary and both artifacts.

### Task 3 — Status page in `app/` (issue #3)

`app/server.py` is a stdlib `http.server` catalogue. Existing `do_GET` routes: `/`, `/index.html`,
`/api/catalog`, `/api/local-check` (conditional), `/healthz`, `/files/…`, `/download/(skill|mcp)/<name>.zip`;
`HEAD` delegates to GET. HTML comes from `APP_DIR`; data paths use `ROOT` (env `CATALOG_ROOT`). Keep all of that.

Add:
- `GET /api/maintainer` → the report JSON. Path: env `MAINTAINER_REPORT`, default
  `ROOT/maintainer/report/latest.json`. Missing → `{"status": "no report yet"}`; unreadable or invalid JSON
  (the checker writes non-atomically, so a half-written file is possible) → `{"status": "report unavailable"}`.
  Never invent a health status.
- A "Toolkit health" section in `index.html`: service · status (coloured GREEN/STALE/BROKEN/UNREACHABLE) ·
  first 1–2 findings with status `broken`/`stale`/`unreachable` (exclude `ok` and `skip`), shown as
  `layer/check: detail` · report `mode` (replay vs live — make it visible) · `checked_at` (report root).
- Report format (`check --json`): `{"checked_at", "mode", "drift", "overall", "services": {svc: LABEL},
  "findings": [{"service","layer","check","status","detail","evidence","seconds"}]}`; finding `status` is
  lowercase (`ok|skip|unreachable|stale|broken`), service labels uppercase.
- Generate a report for local testing: `mt maintainer.check --mode replay --json maintainer/report/latest.json`
  (exit 1 is expected). Run the app with Python 3.12: `uv run --python 3.12 python app/server.py`.
- The `Dockerfile` copies only `app/ skills/ MCP/` and Action artifacts don't reach the app, so in Docker the
  page shows "no report yet" unless a report is mounted (`MAINTAINER_REPORT`). Delivering reports to the
  deployed app is out of scope — mention it in the PR.
- stdlib only, no build step. **Done when** the page renders a valid report, "no report yet" without one, and
  "report unavailable" for an invalid JSON file.

### Task 4 — Draft findings for service owners (issue #4)

- Run `mt maintainer.check --mode live --json /tmp/live.json` once. List non-GREEN findings that are about a
  *service* (not "not learned yet", not outages). For BROKEN on the three newest servers, check the evidence
  for an upstream HTTP error first (see the caveat in §1).
- Known and confirmed: `bioimage-model-zoo`, `metabolic-atlas`, `scilifelab-serve` hard-code
  `transport="streamable-http"` in `__main__` instead of reading `MCP_TRANSPORT` (repo README, "Adding a
  service") → contract STALE.
- Write one draft per owning team (title, the maintainer output, the README rule, a one-line fix) in
  `maintainer/docs/findings-draft.md`. **Do not post** on `DinhLongHuynh/stolt` — @squliyev decides with Long.

## 5. Useful commands (with the `mt` alias from §2)

```bash
mt maintainer.check -s <svc> --mode replay --layers contract,skill   # subset of layers
mt maintainer.check --mode replay --json /tmp/r.json                  # full JSON report
mt maintainer.drift                                                   # list drift cases
mt maintainer.check -s data-repository --mode replay --drift rename-published-date   # demo: BROKEN, exit 2
uv run --python 3.12 python -m unittest discover -s maintainer/tests  # unit tests
```

## 6. Gotchas

- Offline testing (`https_proxy=http://127.0.0.1:9`) also blocks `uv` → add `UV_OFFLINE=1`, and warm the
  dependency cache online first (offline mode can't download Python or packages).
- "toolkit changed since learn" / "eval row changed since learn" → re-run `learn -s <svc>`.
- `check` never writes into `MCP/` or `skills/`; if you see `__pycache__` there, delete it, don't commit it.

---

## Updates (newest last — read these after the brief; they override anything above)

**U1 (13:27) — fork default branch is now `maintainer`.** Section "CI" above says `main`; ignore that. Scheduled
and `workflow_dispatch` runs on the fork come from `maintainer`, so your nightly workflow starts once your PR is
merged into `maintainer`. Still test with the `push: branches: [maintainer-ops]` trigger. Don't change the default
branch yourself. You've been invited as a collaborator on `squliyev/stolt` (push access) — accept the invite first.

**U2 (13:35) — `maintainer` now includes upstream `main` @ `17b9b9b` ("update mcp for funcoup").** FunCoup's MCP
client/server changed upstream. Run `git pull origin maintainer` (or merge it into `maintainer-ops`) **before**
learning FunCoup, so the baseline is learned against the new code. Also: every `uv run` in the maintainer code,
`demo.sh` and README is now pinned to `--python 3.12 --with "fastmcp>=4.2.6,<5"` (same as the `mt` alias above).

**U3 (13:41) — heads-up: at the very end `maintainer/` moves to a top-level `agents/maintainer/`** (next to
`MCP/`, `app/`, `eval/`, `skills/`), after your PRs are merged and before the PR to Long. Samir does the move and
fixes all paths (module becomes `agents.maintainer`, workflow and app paths included). Keep using `maintainer/`
until then. Nothing to do now; just avoid hard-coding the path in more places than needed (one variable in the
workflow is ideal).

### U4: moved to `agents/maintainer/` (PR to Long opened)
- Branch `agents` (fork) = `maintainer` + the move + Long's "update UI" merge. PR: https://github.com/DinhLongHuynh/stolt/pull/8
- New paths: `agents/maintainer/...`; module is `agents.maintainer` (e.g. `python -m agents.maintainer.check --mode replay`). Scripts: `agents/maintainer/demo.sh`, `agents/maintainer/reset.sh`.
- This brief and `findings-draft.md` are NOT in that PR; they stay on the fork's `maintainer` branch.
- Workflow: the `push: maintainer-ops` trigger was dropped; nightly runs once merged to `main`.
- App: Long's new UI; the health table is a panel below the services.
- New work should branch from `agents`, not `maintainer`.
