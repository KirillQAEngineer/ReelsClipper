---
name: implement
description: "Implement a piece of work based on a spec or set of tickets."
disable-model-invocation: true
---

<!-- Адаптировано для ReelsClipper: tdd и code-review заменены агентами проекта, см. CLAUDE.md. -->

Implement the work described by the user in the spec or tickets.

If the user passes a ticket reference, fetch it from the issue tracker (`docs/agents/issue-tracker.md`) and state its title before starting. If the reference is ambiguous, ask.

One ticket = one GitHub issue = one branch = one PR. Work on the ticket's own branch, never on `main`.

Write tests together with the code at the pre-agreed seams (pytest; the constitution requires tests for every logic change). Run typechecking (`uv run mypy src`) and the affected test files regularly. The full suite runs in CI; do not run it locally in a cloud session (it takes longer than 10 minutes).

Once done, commit your work to the ticket's branch, then run the project's chain in this order:

1. Agent `test-runner`: affected tests, then the CI set before the PR. Fix failures and repeat only the failed tests.
2. Agent `code-reviewer`: review against `docs/constitution.md` and the ticket (`gh api repos/{owner}/{repo}/issues/<n>`). Commit fixes on top.
3. Agent `docs-sync`: update `README.md` and `docs/` (never `docs/specs/`, it is a read-only archive).
4. Open the PR with `Closes #<n>`, wait for green CI, post the review, squash merge.

Do not start parallel sub-agents or `implement-spec` unless the user asks.
