"""Hoist a top-level security_concerns dedented out of the review mapping."""
from unittest.mock import Mock, patch

import pytest

from pr_agent.commands.pr_reviewer import PRReviewer


def _load_reviewer(vars_=None) -> PRReviewer:
    reviewer = PRReviewer.__new__(PRReviewer)
    reviewer.vars = vars_ if vars_ is not None else {}
    return reviewer


DEDENTED_NO = """review:
  key_issues_to_review: []
security_concerns: "No"
"""

DEDENTED_YES = """review:
  key_issues_to_review: []
security_concerns: "Yes: SQL injection in the login query built from user input"
"""


def test_dedented_no_is_hoisted_and_approves():
    data = PRReviewer._load_review_yaml(DEDENTED_NO)

    assert data["review"]["security_concerns"] == "No"
    assert "security_concerns" not in data
    assert _load_reviewer()._validate_review_schema(data) is True

    reviewer = _load_reviewer()
    reviewer.parsed_review_data = data
    with patch("pr_agent.commands.pr_reviewer.get_settings") as mock_settings:
        settings = Mock()
        settings.pr_reviewer.get.return_value = True
        mock_settings.return_value = settings
        event, body = reviewer._get_review_gate_decision()

    assert event == "APPROVE"
    assert body is None


def test_dedented_yes_is_hoisted_and_requests_changes():
    data = PRReviewer._load_review_yaml(DEDENTED_YES)

    assert data["review"]["security_concerns"].startswith("Yes: SQL injection")
    assert "security_concerns" not in data
    assert _load_reviewer()._validate_review_schema(data) is True

    reviewer = _load_reviewer()
    reviewer.parsed_review_data = data
    with patch("pr_agent.commands.pr_reviewer.get_settings") as mock_settings:
        settings = Mock()
        settings.pr_reviewer.get.return_value = True
        mock_settings.return_value = settings
        event, body = reviewer._get_review_gate_decision()

    assert event == "REQUEST_CHANGES"
    assert "Security Concern" in body


def test_nested_security_concerns_wins_over_stray_top_level():
    text = """review:
  key_issues_to_review: []
  security_concerns: "No"
security_concerns: "Yes: SQL injection in the login query"
"""
    data = PRReviewer._load_review_yaml(text)

    assert data["review"]["security_concerns"] == "No"
    assert "security_concerns" not in data

    reviewer = _load_reviewer()
    reviewer.parsed_review_data = data
    with patch("pr_agent.commands.pr_reviewer.get_settings") as mock_settings:
        settings = Mock()
        settings.pr_reviewer.get.return_value = True
        mock_settings.return_value = settings
        event, body = reviewer._get_review_gate_decision()

    assert event == "APPROVE"
    assert body is None


@pytest.mark.parametrize("prediction", ["not valid yaml at all", "", "[]"])
def test_non_mapping_predictions_are_unchanged(prediction):
    data = PRReviewer._load_review_yaml(prediction)
    assert not (isinstance(data, dict) and isinstance(data.get("review"), dict))


def test_data_without_review_mapping_is_unchanged():
    data = PRReviewer._load_review_yaml("security_concerns: \"Yes: something\"")
    assert data == {"security_concerns": "Yes: something"}
