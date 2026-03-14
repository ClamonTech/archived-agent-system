from __future__ import annotations

from src.prd_validation import (
    validate_planned_issue, validate_planned_issues,
    _check_criteria_quality, _is_duplicate, _is_duplicate_within_batch,
)

_GOOD_BODY = (
    "## What\nImplement JWT-based authentication with bcrypt password hashing.\n\n"
    "## Acceptance Criteria\n"
    "- [ ] POST /auth/login returns a JWT token with status 200\n"
    "- [ ] Protected routes reject invalid tokens with status 401\n\n"
    "## Verify\n`pytest tests/test_auth.py -q`\n\n"
    "## Dependencies\nNone"
)


class TestValidatePlannedIssue:
    def test_valid_issue(self):
        issue = {"title": "Add user authentication with JWT", "body": _GOOD_BODY}
        assert validate_planned_issue(issue) == []

    def test_missing_title(self):
        problems = validate_planned_issue({"title": "", "body": "something"})
        assert "missing title" in problems[0]

    def test_missing_body(self):
        problems = validate_planned_issue({"title": "Fix bug", "body": ""})
        assert "missing body" in problems[0]

    def test_missing_what_section(self):
        issue = {
            "title": "Fix login",
            "body": "## Acceptance Criteria\n- [ ] User can log in successfully\n\n## Verify\n`pytest`",
        }
        problems = validate_planned_issue(issue)
        assert any("## What" in p for p in problems)

    def test_missing_acceptance_criteria(self):
        issue = {"title": "Fix login", "body": "## What\nFix it.\n\n## Verify\n`pytest`"}
        problems = validate_planned_issue(issue)
        assert any("Acceptance" in p for p in problems)

    def test_missing_verify(self):
        issue = {
            "title": "Fix login",
            "body": "## What\nFix it.\n\n## Acceptance Criteria\n- [ ] Login endpoint returns 200",
        }
        problems = validate_planned_issue(issue)
        assert any("Verify" in p for p in problems)

    def test_too_long_title(self):
        issue = {"title": "A" * 101, "body": _GOOD_BODY}
        problems = validate_planned_issue(issue)
        assert any("too long" in p for p in problems)

    def test_vague_title(self):
        issue = {"title": "Add tests", "body": _GOOD_BODY}
        problems = validate_planned_issue(issue)
        assert any("vague" in p for p in problems)

    def test_too_many_criteria(self):
        criteria = "\n".join(f"- [ ] Criterion number {i} is specific" for i in range(8))
        issue = {
            "title": "Big feature",
            "body": f"## What\nBig.\n\n## Acceptance Criteria\n{criteria}\n\n## Verify\n`test`",
        }
        problems = validate_planned_issue(issue)
        assert any("too many" in p for p in problems)

    def test_no_checkboxes(self):
        issue = {
            "title": "Fix something",
            "body": "## What\nFix.\n\n## Acceptance Criteria\n- works well\n\n## Verify\n`test`",
        }
        problems = validate_planned_issue(issue)
        assert any("checkboxes" in p for p in problems)

    def test_empty_verify_section(self):
        issue = {
            "title": "Fix something",
            "body": "## What\nFix.\n\n## Acceptance Criteria\n- [ ] Login returns 200\n\n## Verify\n",
        }
        problems = validate_planned_issue(issue)
        assert any("empty" in p for p in problems)


class TestCriteriaQuality:
    def test_vague_criterion(self):
        body = "## Acceptance Criteria\n- [ ] works properly"
        problems = _check_criteria_quality(body)
        assert any("vague" in p for p in problems)

    def test_too_short_criterion(self):
        body = "## Acceptance Criteria\n- [ ] done"
        problems = _check_criteria_quality(body)
        assert any("short" in p or "not actionable" in p for p in problems)

    def test_not_actionable_criterion(self):
        body = "## Acceptance Criteria\n- [ ] completed"
        problems = _check_criteria_quality(body)
        assert any("not actionable" in p for p in problems)

    def test_good_criteria(self):
        body = (
            "## Acceptance Criteria\n"
            "- [ ] POST /api/login returns 200 with JWT token\n"
            "- [ ] Invalid credentials return 401 error\n"
        )
        problems = _check_criteria_quality(body)
        assert problems == []


class TestVerifyExecutability:
    def test_executable_command(self):
        from src.prd_validation import _check_verify_executability
        body = "## Verify\n`pytest tests/test_api.py -q`"
        assert _check_verify_executability(body) == []

    def test_prose_command(self):
        from src.prd_validation import _check_verify_executability
        body = "## Verify\n`Check that the login page renders correctly`"
        problems = _check_verify_executability(body)
        assert any("not be executable" in p for p in problems)

    def test_npm_command(self):
        from src.prd_validation import _check_verify_executability
        body = "## Verify\n`npm test`"
        assert _check_verify_executability(body) == []

    def test_playwright_command(self):
        from src.prd_validation import _check_verify_executability
        body = "## Verify\n`npx playwright test tests/e2e/login.spec.ts`"
        assert _check_verify_executability(body) == []


class TestDomainPatterns:
    def test_auth_story_without_security(self):
        from src.prd_validation import _check_domain_patterns
        problems = _check_domain_patterns(
            "Add user login endpoint",
            "## What\nAdd login.\n\n## Acceptance Criteria\n- [ ] Users can log in"
        )
        assert any("security" in p for p in problems)

    def test_auth_story_with_security(self):
        from src.prd_validation import _check_domain_patterns
        problems = _check_domain_patterns(
            "Add user login page",
            "## What\nAdd login with bcrypt hashing and input validation"
        )
        assert problems == []

    def test_api_story_without_response(self):
        from src.prd_validation import _check_domain_patterns
        problems = _check_domain_patterns(
            "Add REST API endpoint",
            "## What\nAdd an endpoint"
        )
        assert any("request/response" in p for p in problems)

    def test_non_domain_story(self):
        from src.prd_validation import _check_domain_patterns
        problems = _check_domain_patterns(
            "Set up project structure",
            "## What\nInitialize the project with the right folder structure"
        )
        assert problems == []


class TestDuplicateDetection:
    def test_exact_duplicate(self):
        assert _is_duplicate("Add logging", ["Add logging", "Fix auth"]) == "Add logging"

    def test_fuzzy_duplicate(self):
        result = _is_duplicate("Add config validation", ["Add configuration validation"])
        assert result is not None

    def test_no_duplicate(self):
        assert _is_duplicate("Add auth module", ["Fix database", "Update README"]) is None

    def test_batch_duplicate(self):
        result = _is_duplicate_within_batch("Add user authentication", ["Add user auth module"])
        assert result is not None

    def test_batch_no_duplicate(self):
        assert _is_duplicate_within_batch("Add auth", ["Fix database"]) is None


class TestValidatePlannedIssues:
    def test_filters_invalid(self):
        issues = [
            {"title": "Good issue", "body": _GOOD_BODY},
            {"title": "", "body": "no title"},
        ]
        valid, rejected = validate_planned_issues(issues)
        assert len(valid) == 1
        assert len(rejected) == 1

    def test_all_valid(self):
        issues = [
            {"title": "Add user authentication with JWT", "body": _GOOD_BODY},
            {"title": "Set up PostgreSQL database schema", "body": _GOOD_BODY},
        ]
        valid, rejected = validate_planned_issues(issues)
        assert len(valid) == 2
        assert len(rejected) == 0

    def test_all_invalid(self):
        issues = [{"title": "", "body": ""}, {"title": "x", "body": ""}]
        valid, rejected = validate_planned_issues(issues)
        assert len(valid) == 0
        assert len(rejected) == 2

    def test_rejects_duplicate_of_existing(self):
        issues = [{"title": "Add user login", "body": _GOOD_BODY}]
        valid, rejected = validate_planned_issues(issues, existing_titles=["Add user login"])
        assert len(valid) == 0
        assert any("duplicate" in p for p in rejected[0]["_problems"])

    def test_rejects_duplicate_within_batch(self):
        issues = [
            {"title": "Add auth module", "body": _GOOD_BODY},
            {"title": "Add authentication module", "body": _GOOD_BODY},
        ]
        valid, rejected = validate_planned_issues(issues)
        assert len(valid) == 1
        assert len(rejected) == 1

    def test_allows_distinct_issues(self):
        issues = [
            {"title": "Add user authentication", "body": _GOOD_BODY},
            {"title": "Set up database schema", "body": _GOOD_BODY},
        ]
        valid, rejected = validate_planned_issues(issues)
        assert len(valid) == 2
        assert len(rejected) == 0
