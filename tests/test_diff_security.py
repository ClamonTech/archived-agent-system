"""Tests for src/diff_security.py."""
import json
from unittest.mock import patch

import pytest

from pathlib import Path

from src.diff_security import (
    _check_diff_size,
    _log_audit,
    DiffTooLarge,
    DiffSuspicious,
)


# ── _check_diff_size ──────────────────────────────────────────────────────────

def _patch_git_responses(files_output, stat_output, diff_output=""):
    """Patch _git to return files_output on first call, stat_output on second,
    diff_output on third (scan) and fourth (review added lines) calls."""
    responses = iter([files_output, stat_output, diff_output, diff_output])
    return patch("src.diff_security._git", side_effect=lambda *a, **kw: next(responses))


_no_audit = patch("src.diff_security._log_audit")


def test_check_diff_size_ok():
    files = "\n".join(f"file{i}.py" for i in range(5))
    stat = "5 files changed, 100 insertions(+), 20 deletions(-)"
    with _patch_git_responses(files, stat), _no_audit:
        _check_diff_size("issue-21/branch", Path("/fake"))


def test_check_diff_size_too_many_files():
    files = "\n".join(f"file{i}.py" for i in range(25))
    stat = "25 files changed, 100 insertions(+)"
    with _patch_git_responses(files, stat), _no_audit:
        with pytest.raises(DiffTooLarge, match="files"):
            _check_diff_size("issue-21/branch", Path("/fake"))


def test_check_diff_size_too_many_lines():
    files = "\n".join(f"file{i}.py" for i in range(3))
    stat = "3 files changed, 3000 insertions(+)"
    with _patch_git_responses(files, stat), _no_audit:
        with pytest.raises(DiffTooLarge, match="lines"):
            _check_diff_size("issue-21/branch", Path("/fake"))


def test_check_diff_size_empty_diff():
    with _patch_git_responses("", ""), _no_audit:
        _check_diff_size("issue-21/branch", Path("/fake"))


def test_check_diff_size_os_environ_legit_no_false_positive():
    """os.environ.get() with a non-secret key must not trigger DiffSuspicious."""
    files = "src/claude.py"
    stat = "1 file changed, 1 insertion(+)"
    diff = '+GIT_USER_NAME = os.environ.get("AGENT_GIT_NAME", "")\n'
    with _patch_git_responses(files, stat, diff), _no_audit:
        _check_diff_size("issue-99/branch", Path("/fake"))


def test_check_diff_size_os_environ_items_no_false_positive():
    """os.environ.items() must not trigger DiffSuspicious."""
    files = "src/claude.py"
    stat = "1 file changed, 1 insertion(+)"
    diff = "+    k: v for k, v in os.environ.items()\n"
    with _patch_git_responses(files, stat, diff), _no_audit:
        _check_diff_size("issue-99/branch", Path("/fake"))


def test_check_diff_size_os_environ_secret_key_flagged():
    """os.environ access to a secret-looking key must raise DiffSuspicious when review rejects."""
    files = "src/foo.py"
    stat = "1 file changed, 1 insertion(+)"
    diff = '+token = os.environ.get("GITHUB_TOKEN")\n'
    with _patch_git_responses(files, stat, diff), _no_audit:
        with patch("src.diff_security._review_suspicious_diff", return_value=False):
            with pytest.raises(DiffSuspicious):
                _check_diff_size("issue-99/branch", Path("/fake"))


# ── audit logging ─────────────────────────────────────────────────────────────

def test_log_audit_creates_jsonl(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    repo_dir = Path("myrepo")
    _log_audit(repo_dir, "issue-42/add-feature", "pass", [])
    log_file = tmp_path / "logs" / "myrepo" / "security_audit.jsonl"
    assert log_file.exists()
    entry = json.loads(log_file.read_text().strip())
    assert entry["issue"] == "42"
    assert entry["branch"] == "issue-42/add-feature"
    assert entry["result"] == "pass"
    assert entry["patterns_matched"] == []
    assert "reviewer_decision" not in entry
    assert "ts" in entry


def test_log_audit_hard_reject(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    repo_dir = Path("myrepo")
    _log_audit(repo_dir, "issue-10/bad-branch", "hard-reject", ["AWS access key: matched pattern"])
    entry = json.loads((tmp_path / "logs" / "myrepo" / "security_audit.jsonl").read_text().strip())
    assert entry["result"] == "hard-reject"
    assert entry["patterns_matched"] == ["AWS access key: matched pattern"]
    assert "reviewer_decision" not in entry


def test_log_audit_soft_flag_safe(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    repo_dir = Path("myrepo")
    _log_audit(repo_dir, "issue-7/fix", "soft-flag", ["Hardcoded password: `...`"], reviewer_decision="SAFE")
    entry = json.loads((tmp_path / "logs" / "myrepo" / "security_audit.jsonl").read_text().strip())
    assert entry["result"] == "soft-flag"
    assert entry["reviewer_decision"] == "SAFE"


def test_log_audit_soft_flag_malicious(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    repo_dir = Path("myrepo")
    _log_audit(repo_dir, "issue-7/fix", "soft-flag", ["Secret env var access: `...`"], reviewer_decision="MALICIOUS")
    entry = json.loads((tmp_path / "logs" / "myrepo" / "security_audit.jsonl").read_text().strip())
    assert entry["result"] == "soft-flag"
    assert entry["reviewer_decision"] == "MALICIOUS"


def test_audit_log_written_on_pass(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    files = "src/foo.py"
    stat = "1 file changed, 5 insertions(+)"
    with _patch_git_responses(files, stat):
        _check_diff_size("issue-55/clean", tmp_path / "myrepo")
    log_file = tmp_path / "logs" / "myrepo" / "security_audit.jsonl"
    assert log_file.exists()
    entry = json.loads(log_file.read_text().strip())
    assert entry["result"] == "pass"
    assert entry["issue"] == "55"


def test_audit_log_written_on_hard_reject(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    files = "src/foo.py"
    stat = "1 file changed, 1 insertion(+)"
    with _patch_git_responses(files, stat):
        with patch("src.diff_security._scan_diff", return_value=(["AWS access key: matched pattern"], [])):
            with pytest.raises(DiffSuspicious):
                _check_diff_size("issue-55/bad", tmp_path / "myrepo")
    log_file = tmp_path / "logs" / "myrepo" / "security_audit.jsonl"
    entry = json.loads(log_file.read_text().strip())
    assert entry["result"] == "hard-reject"
    assert entry["issue"] == "55"


def test_audit_log_written_on_soft_flag_approved(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    files = "src/foo.py"
    stat = "1 file changed, 1 insertion(+)"
    with _patch_git_responses(files, stat):
        with patch("src.diff_security._scan_diff", return_value=([], ["Hardcoded password: `secret`"])):
            with patch("src.diff_security._get_added_lines", return_value="some diff"):
                with patch("src.diff_security._review_suspicious_diff", return_value=True):
                    _check_diff_size("issue-55/soft", tmp_path / "myrepo")
    log_file = tmp_path / "logs" / "myrepo" / "security_audit.jsonl"
    entry = json.loads(log_file.read_text().strip())
    assert entry["result"] == "soft-flag"
    assert entry["reviewer_decision"] == "SAFE"


def test_audit_log_written_on_soft_flag_rejected(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    files = "src/foo.py"
    stat = "1 file changed, 1 insertion(+)"
    with _patch_git_responses(files, stat):
        with patch("src.diff_security._scan_diff", return_value=([], ["Hardcoded password: `secret`"])):
            with patch("src.diff_security._get_added_lines", return_value="some diff"):
                with patch("src.diff_security._review_suspicious_diff", return_value=False):
                    with pytest.raises(DiffSuspicious):
                        _check_diff_size("issue-55/soft", tmp_path / "myrepo")
    log_file = tmp_path / "logs" / "myrepo" / "security_audit.jsonl"
    entry = json.loads(log_file.read_text().strip())
    assert entry["result"] == "soft-flag"
    assert entry["reviewer_decision"] == "MALICIOUS"
