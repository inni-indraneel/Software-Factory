# Engineering standards checklist (reviewer)

Replace these with the real Coditas standards before the event.

1. The diff implements every acceptance criterion in the spec, and nothing outside it.
2. New behaviour has tests. Tests assert behaviour, not implementation details.
3. No commented-out code, debug prints, or stray TODOs.
4. Errors are handled explicitly. No bare `except`, no silently swallowed failures.
5. Names are clear and follow the conventions of the surrounding code.
6. No secrets, credentials, or personal data in code or tests.
7. No new dependencies unless the spec asks for them.
8. Input from users or external sources is validated at the boundary.
9. Changes are minimal. No unrelated refactors or formatting churn.
10. Non-obvious logic has a short comment explaining why.
