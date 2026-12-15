# Project Instructions

## 1. Project Context

Babylon (Cosmo Tech) deploys Cosmo Tech resources (organization, solution, workspace) on Kubernetes. It combines:

- **CLI:** Click (`Babylon/commands/`), organized into command groups, macros (`apply`, `destroy`), namespaces, contexts, and shared utilities.
- **Core:** business logic shared by the CLI and the API (`Babylon/core/`).
- **API:** FastAPI with Pydantic v2 (`babylon_api/`); each operation runs as a Kubernetes Job.
- **Package management:** `uv` (`pyproject.toml` and `uv.lock`).
- **Testing:** pytest (`tests/unit/`), lint with ruff.

Follow the existing project structure, naming conventions, decorators, logging, and error-handling patterns.

Keep CLI and API interfaces separate from business logic. Both must reuse `Babylon/core`.

## 2. Engineering Principles

**Mandatory:** Follow the Ponytail guidelines defined in `.github/skills/ponytail/SKILL.md`, including the `ponytail-audit` and `ponytail-review` practices.

Apply YAGNI and KISS: prefer the smallest safe change that fully solves the problem.

Before implementing:

- Inspect relevant files, existing implementations, callers, and tests.
- Reuse existing helpers, services, decorators, and dependencies.
- Prefer Python standard library and native framework features.
- Check `pyproject.toml` before introducing dependencies.
- Avoid unnecessary abstractions, wrappers, configuration, and speculative features.

## 3. Coding Standards

- Keep changes focused and minimal.
- Avoid duplicating existing logic.
- Keep functions and classes simple and readable.
- Add comments only to explain non-obvious decisions.
- Preserve backward compatibility unless explicitly requested.
- Follow existing typing and formatting conventions (Python >= 3.12, native type hints, no `from __future__ import annotations`).
- Imports at the top of the module, no lazy imports.

Never compromise on:

- Input validation at system boundaries.
- Security and secret protection.
- Proper error handling.
- Tests for critical or risky behavior.

For deliberate shortcuts, use:

`# shortcut: <known limitation>, <when/how to revisit>`

## 4. Architecture Guidelines

### Click CLI

- Keep command callbacks thin.
- Handle argument parsing, context, namespace, dry-run, and output formatting at the CLI layer.
- Delegate business operations to `Babylon/core`.
- Support existing output conventions.

### FastAPI

- Use typed Pydantic models for request and response boundaries.
- Reuse dependencies through `Depends()`.
- Return appropriate HTTP status codes.
- Never expose internal stack traces, secrets, or sensitive implementation details.

### Core

- Keep business logic framework-independent: no Click, no `sys.exit`, no prompts.
- Raise typed errors from `Babylon/core/errors.py`; the CLI or the API formats them.
- Make core functionality independently testable.

### Kubernetes

- In-cluster auth uses the pod ServiceAccount: permissions come from its RBAC (`deploy/helm/babylon-api/templates/rbac.yaml`), not from Babylon.
- A new Kubernetes call needs its RBAC rule (least privilege).

## 5. Implementation Decisions

For non-trivial architectural changes, technical decisions, or significant implementations, create or update:

`docs/design/IMPLEMENTATION_PLAN_<NAME>.md`

Include:

- Context and verification.
- Decisions and trade-offs.
- Implementation steps and affected files.
- Testing and migration considerations.

Minor bug fixes and straightforward refactoring do not require an implementation plan.

## 6. Testing & Review

Use pytest and follow existing test conventions:

```bash
uv run --group dev --extra api pytest tests/unit -q
uvx ruff check && uvx ruff format --check
```

When implementing or reviewing changes:

- Run relevant tests.
- Check affected callers and interfaces.
- Verify error handling and edge cases.
- Check dry-run behavior where applicable.
- Look for dead code, duplication, unnecessary complexity, and regressions.

Do not claim tests or checks passed unless they were actually executed.

## 7. Final Response

For coding tasks, provide a concise summary including:

- What changed.
- Tests and checks performed (or not performed).
- Any relevant limitations, trade-offs, or remaining risks.
