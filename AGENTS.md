# AGENTS.md — Minimal Dark Factory Agent Contract

> **Inverted Pyramid Rule**: Never bloat this file with natural-language rules.
> If the same mistake happens twice, promote it into **Design -> Types -> Lint -> Hook -> CI** instead of adding prose here.

## 1. Hard Boundaries (Enforced Mechanically — Do Not Bypass)
- **Writable by Coding Agents**: `app/**` only (`app/core/` must remain Pure Functional Core with zero I/O imports and <= 400 lines/file).
- **Immutable (L3 Operator-Only)**: `holdout/**`, `specs/laws/**`, `factory/policies/**`, `factory/hooks/**`. Never mix L3 and `app/**` in one PR.
- **Exploration Lane (0.0x Harness Tax)**: Work under `explore/<id>/` on branch `explore/<id>`. Never merge `explore/**` to `main`; distill via `./factory-ctl graduate`.

## 2. Verify-Change Contract (Able-to-Fail + Unverified Disclosure)
1. **Pre-Flight**: Run `./factory-ctl triage <paths>` and `./factory-ctl lint-spec` (must be `100/100`) before coding.
2. **Verify**: Run `./factory-ctl blueprint --changed <paths>` (or `./factory-ctl run --format pretty`).
3. **Able to Fail**: For bug fixes or new guardrails, verify the check fails on the broken state before passing on the fix.
4. **Disclose Unverified**: Always report what was NOT mechanically verified (e.g., IDOR/CSRF/SSRF, live external APIs, UI, non-Python files).

## 3. Minimal Daily Commands
- **Explore**: `./factory-ctl explore init|check|kill|prune` -> `./factory-ctl graduate --from <id> --deep-distill`
- **Build**: `./factory-ctl triage <paths>` -> `./factory-ctl lint-spec` -> `./factory-ctl blueprint --changed <paths>`
- **Operate**: `./factory-ctl doctor` | `./factory-ctl operator-promote` | `./factory-ctl seal` | `./factory-ctl telemetry`

## 4. Session & Review Hygiene
- Keep sessions short-lived and stateless (Design = Issue / Spec, Implementation = PR).
- Never use `git commit --no-verify`. Never invoke cloud `*-admin` profiles or read `.env*` / `~/.aws/config` (see `factory/templates/agent-deny-policy.json.example`).
- Full 3-persona manual: `docs/user-guide.md`
