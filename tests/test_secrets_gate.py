import pytest

from factory import gates
from factory.config import DEFAULT_SECRET_PATTERNS


def diff(path: str, *added: str) -> str:
    body = "\n".join("+" + line for line in added)
    return f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n@@ -0,0 +1 @@\n{body}\n"


def check(text: str, extra: list[str] | None = None) -> gates.GateResult:
    return gates.secrets_gate(text, [*DEFAULT_SECRET_PATTERNS, *(extra or [])])


# The lines that failed RUN-011 (the real Buildathon task): fixtures in the agent's own tests.
RUN_011 = [
    'const app = await buildApp({ db, jwtSecret: "test-secret" });',
    ('const login = async (email) => (await app.inject({ method: "POST", url: "/api/auth/login", '
     'payload: { email, password: "correct-horse-battery" } })).json();'),
]


@pytest.mark.parametrize("path", [
    "apps/api/test/auth.test.ts", "apps/api/test/auto-plan.test.ts", "tests/test_login.py",
    "src/__tests__/app.js", "web/e2e/login.spec.js", "pkg/auth_test.go", "src/app.spec.ts",
])
def test_fixtures_in_test_files_do_not_fail_the_run(path):
    result = check(diff(path, *RUN_011))
    assert result.passed, result.detail


@pytest.mark.parametrize("line", [
    'const jwtSecret = "s3cr3t-value-9f8e7d6c";',
    'password: "Tr0ub4dor&3-prod"',
    "API_KEY = 'a1b2c3d4e5f6a7b8'",
    'token: "9f8e7d6c5b4a3f2e1d0c"',
])
def test_a_real_looking_credential_in_source_still_fails(line):
    result = check(diff("apps/api/src/config.ts", line))
    assert not result.passed and result.blocking
    assert "apps/api/src/config.ts:" in result.detail  # says which file


@pytest.mark.parametrize("line", [
    'secret: "your-secret-here"', 'password: "changeme123"', 'token: "example-token-value"',
    'password: "<your-password>"', 'secret = "${JWT_SECRET_VALUE}"', 'password: "xxxxxxxxxx"',
    'jwtSecret: "dev-secret-do-not-use"', 'password: "password123"', 'db: "localhost-password"',
])
def test_obvious_placeholders_in_source_are_ignored(line):
    assert check(diff("apps/api/src/config.ts", line)).passed


def test_real_credential_formats_fail_everywhere_even_in_tests():
    for path in ("apps/api/test/a.test.ts", "src/config.ts", "README.md"):
        for line in ('const k = "AKIAABCDEFGHIJKLMNOP";', "-----BEGIN RSA PRIVATE KEY-----",
                     'const t = "ghp_' + "a" * 36 + '";', 'x = "llm_' + "ab" * 20 + '"'):
            assert not check(diff(path, line)).passed, (path, line)


def test_the_factorys_own_keys_fail_everywhere_even_in_tests():
    key = "openrouter-key-" + "9f" * 12  # a format no pattern knows: caught as a literal value
    import re
    for path in ("apps/api/test/a.test.ts", "src/config.ts"):
        result = check(diff(path, f'const k = "{key}";'), extra=[re.escape(key)])
        assert not result.passed


def test_only_added_lines_count_and_each_hit_names_its_file():
    text = (diff("src/a.ts", 'const ok = 1;')
            + "-const old = \"password: 'removed-value-123'\";\n"
            + diff("src/b.ts", 'const jwtSecret = "s3cr3t-value-9f8e7d6c";'))
    result = check(text)
    assert not result.passed
    assert "src/b.ts:" in result.detail and "src/a.ts" not in result.detail
    assert "removed-value" not in result.detail


def test_one_diff_with_a_test_fixture_and_a_real_secret_flags_only_the_secret():
    text = (diff("apps/api/test/auth.test.ts", *RUN_011)
            + diff("apps/api/src/config.ts", 'const apiKey = "sk_live_9f8e7d6c5b4a3f2e";'))
    result = check(text)
    assert not result.passed
    assert "src/config.ts:" in result.detail and "auth.test.ts" not in result.detail
