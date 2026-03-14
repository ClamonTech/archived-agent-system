from __future__ import annotations

from src.prd_validation import validate_planned_issue, validate_planned_issues


class TestValidatePlannedIssue:
    def test_valid_issue(self):
        issue = {
            "title": "Add user authentication with JWT",
            "body": (
                "## What\nImplement JWT-based auth.\n\n"
                "## Acceptance Criteria\n"
                "- [ ] POST /auth/login returns JWT token\n"
                "- [ ] Protected routes reject invalid tokens\n\n"
                "## Verify\n`pytest tests/test_auth.py -q`\n\n"
                "## Dependencies\nNone"
            ),
        }
        problems = validate_planned_issue(issue)
        assert problems == []

    def test_missing_title(self):
        problems = validate_planned_issue({"title": "", "body": "something"})
        assert "missing title" in problems[0]

    def test_missing_body(self):
        problems = validate_planned_issue({"title": "Fix bug", "body": ""})
        assert "missing body" in problems[0]

    def test_missing_what_section(self):
        issue = {
            "title": "Fix login",
            "body": "## Acceptance Criteria\n- [ ] works\n\n## Verify\n`pytest`",
        }
        problems = validate_planned_issue(issue)
        assert any("## What" in p for p in problems)

    def test_missing_acceptance_criteria(self):
        issue = {
            "title": "Fix login",
            "body": "## What\nFix it.\n\n## Verify\n`pytest`",
        }
        problems = validate_planned_issue(issue)
        assert any("Acceptance" in p for p in problems)

    def test_missing_verify(self):
        issue = {
            "title": "Fix login",
            "body": "## What\nFix it.\n\n## Acceptance Criteria\n- [ ] works",
        }
        problems = validate_planned_issue(issue)
        assert any("Verify" in p for p in problems)

    def test_too_long_title(self):
        issue = {
            "title": "A" * 101,
            "body": "## What\nX\n\n## Acceptance Criteria\n- [ ] y\n\n## Verify\n`z`",
        }
        problems = validate_planned_issue(issue)
        assert any("too long" in p for p in problems)

    def test_vague_title(self):
        issue = {
            "title": "Add tests",
            "body": "## What\nX\n\n## Acceptance Criteria\n- [ ] y\n\n## Verify\n`z`",
        }
        problems = validate_planned_issue(issue)
        assert any("vague" in p for p in problems)

    def test_too_many_criteria(self):
        criteria = "\n".join(f"- [ ] Criterion {i}" for i in range(8))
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
            "body": "## What\nFix.\n\n## Acceptance Criteria\n- [ ] done\n\n## Verify\n",
        }
        problems = validate_planned_issue(issue)
        assert any("empty" in p for p in problems)


class TestValidatePlannedIssues:
    def test_filters_invalid(self):
        issues = [
            {"title": "Good issue", "body": "## What\nX\n\n## Acceptance Criteria\n- [ ] y\n\n## Verify\n`z`"},
            {"title": "", "body": "no title"},
        ]
        valid, rejected = validate_planned_issues(issues)
        assert len(valid) == 1
        assert len(rejected) == 1

    def test_all_valid(self):
        issues = [
            {"title": "Issue 1", "body": "## What\nA\n\n## Acceptance Criteria\n- [ ] b\n\n## Verify\n`c`"},
            {"title": "Issue 2", "body": "## What\nD\n\n## Acceptance Criteria\n- [ ] e\n\n## Verify\n`f`"},
        ]
        valid, rejected = validate_planned_issues(issues)
        assert len(valid) == 2
        assert len(rejected) == 0

    def test_all_invalid(self):
        issues = [{"title": "", "body": ""}, {"title": "x", "body": ""}]
        valid, rejected = validate_planned_issues(issues)
        assert len(valid) == 0
        assert len(rejected) == 2
