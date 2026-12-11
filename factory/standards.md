# Engineering standards (default)

These are the defaults the reviewer checks against until the Coditas skills pack is provided. Replace this file, or point `standards_path` in `config.yaml` at the official version.

1. Every behaviour change ships with automated tests that fail without the change and pass with it.
2. The repository's existing test suite passes. Do not delete, skip or weaken existing tests.
3. Follow the existing code style, naming and folder layout of the repository.
4. Keep the change focused on the request: no unrelated refactors or drive-by edits.
5. No secrets, tokens, passwords or credentials in code, tests or config.
6. Handle errors explicitly; do not swallow exceptions silently.
7. Public functions and endpoints have clear names; add or update docs where the repo keeps them.
8. No debug output, commented-out code or TODOs left behind.
