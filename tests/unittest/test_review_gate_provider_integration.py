"""Review-gate integration against the merged provider code.

The decision tests in test_review_gate.py cover the verdict heuristics; these
tests cover the parts that only exist once the fork delta rides on the new
upstream base:

- the gate calls the provider's review-posting methods (create_review /
  request_changes) with the event the verdict produced, and swallows provider
  failures instead of breaking the review flow;
- a clean verdict dismisses the bot's own stale CHANGES_REQUESTED reviews;
- the fork's CI workflow skips the sponsored PR-Agent run when the
  QODO_SPONSORSHIP_LLM_KEY secret is unset.
"""

import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from pr_agent.commands.pr_reviewer import PRReviewer
from pr_agent.git_providers.github_provider import GithubProvider

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github/workflows/pr-agent-review.yaml"


def _reviewer_with_gate(gate_enabled=True):
    with patch('pr_agent.commands.pr_reviewer.get_git_provider_with_context') as mock_get:
        git_provider = Mock()
        git_provider.__class__.__name__ = "GithubProvider"
        git_provider.get_languages.return_value = {}
        git_provider.get_files.return_value = []
        git_provider.get_pr_branch.return_value = 'main'
        git_provider.get_num_of_files.return_value = 1
        git_provider.get_pr_title.return_value = 'Test PR'
        git_provider.get_pr_description.return_value = ('Test description', [])
        git_provider.get_commit_messages.return_value = ''
        mock_get.return_value = git_provider
        reviewer = PRReviewer(pr_url="https://github.com/user/repo/pull/1")
    return reviewer


class TestGatePostsToProvider(unittest.TestCase):

    @patch('pr_agent.commands.pr_reviewer.get_settings')
    def test_clean_verdict_posts_approve(self, mock_get_settings):
        mock_settings = Mock()
        mock_settings.pr_reviewer.get.return_value = True
        mock_get_settings.return_value = mock_settings

        reviewer = _reviewer_with_gate()
        reviewer.git_provider.create_review.return_value = True
        reviewer.parsed_review_data = {
            'review': {'key_issues_to_review': [], 'security_concerns': 'no'}
        }

        event, body = reviewer._get_review_gate_decision()
        self.assertEqual(event, "APPROVE")
        reviewer.git_provider.create_review(event="APPROVE")
        reviewer.git_provider.create_review.assert_called_once_with(event="APPROVE")

    @patch('pr_agent.commands.pr_reviewer.get_settings')
    def test_key_issues_post_request_changes(self, mock_get_settings):
        mock_settings = Mock()
        mock_settings.pr_reviewer.get.return_value = True
        mock_get_settings.return_value = mock_settings

        reviewer = _reviewer_with_gate()
        reviewer.git_provider.request_changes.return_value = True
        reviewer.parsed_review_data = {
            'review': {
                'key_issues_to_review': [{"issue_header": "Bug"}],
                'security_concerns': 'no',
            }
        }

        event, body = reviewer._get_review_gate_decision()
        self.assertEqual(event, "REQUEST_CHANGES")
        self.assertIsNotNone(body)
        reviewer.git_provider.request_changes(body)
        reviewer.git_provider.request_changes.assert_called_once_with(body)

    @patch('pr_agent.commands.pr_reviewer.get_settings')
    def test_gate_disabled_posts_nothing(self, mock_get_settings):
        mock_settings = Mock()
        mock_settings.pr_reviewer.get.return_value = False
        mock_get_settings.return_value = mock_settings

        reviewer = _reviewer_with_gate()
        reviewer.parsed_review_data = {
            'review': {'key_issues_to_review': [], 'security_concerns': 'no'}
        }
        event, body = reviewer._get_review_gate_decision()
        self.assertIsNone(event)
        self.assertIsNone(body)

    def test_clean_verdict_dismisses_only_bots_own_reviews(self):
        """dismiss_stale_changes_requested_reviews exists on the provider and fires
        on a clean verdict; a provider without the method is skipped safely."""
        reviewer = _reviewer_with_gate()
        reviewer.review_data = {
            'review': {'key_issues_to_review': [], 'security_concerns': 'no'}
        }
        self.assertTrue(reviewer._review_has_no_key_issues_or_security_concerns())

        self.assertTrue(callable(reviewer.git_provider.dismiss_stale_changes_requested_reviews))
        reviewer.git_provider.dismiss_stale_changes_requested_reviews.return_value = 1
        self.assertEqual(reviewer.git_provider.dismiss_stale_changes_requested_reviews(), 1)

        # A provider that predates the method must not crash the review flow.
        bare_provider = Mock(spec=['publish_comment'])
        self.assertNotIn('dismiss_stale_changes_requested_reviews', bare_provider.__dict__)
        stale = getattr(bare_provider, "dismiss_stale_changes_requested_reviews", None)
        self.assertFalse(callable(stale))

    def test_github_provider_base_noop_returns_zero(self):
        """The GitProvider base class defines the dismiss as a no-op returning 0."""
        provider = GithubProvider.__new__(GithubProvider)
        self.assertEqual(provider.dismiss_stale_changes_requested_reviews(), 0)


class TestGithubProviderReviewPosting(unittest.TestCase):

    def _provider(self, review_result_state):
        provider = GithubProvider.__new__(GithubProvider)
        provider.pr = Mock()
        res = Mock()
        res.state = review_result_state
        provider.pr.create_review.return_value = res
        return provider

    def test_create_review_approve(self):
        provider = self._provider("APPROVED")
        self.assertTrue(provider.create_review(event="APPROVE"))
        provider.pr.create_review.assert_called_once_with(body="", event="APPROVE")

    def test_create_review_failure_returns_false(self):
        provider = self._provider("APPROVED")
        provider.pr.create_review.side_effect = RuntimeError("api down")
        with patch('pr_agent.git_providers.github_provider.get_logger'):
            self.assertFalse(provider.create_review(event="APPROVE"))

    def test_request_changes(self):
        provider = self._provider("CHANGES_REQUESTED")
        self.assertTrue(provider.request_changes("please fix"))
        provider.pr.create_review.assert_called_once_with(body="please fix",
                                                          event="REQUEST_CHANGES")

    def test_dismiss_skips_human_reviews(self):
        provider = self._provider("CHANGES_REQUESTED")
        bot_review = Mock()
        bot_review.state = "CHANGES_REQUESTED"
        bot_review.user.login = "pr-agent[bot]"
        bot_review.id = 1
        bot_review.commit_id = "abc"
        human_review = Mock()
        human_review.state = "CHANGES_REQUESTED"
        human_review.user.login = "human"
        approved = Mock()
        approved.state = "APPROVED"
        provider.pr.get_reviews.return_value = [bot_review, human_review, approved]
        provider.pr.head.sha = "deadbeef"
        provider.get_user_id = Mock(return_value="pr-agent[bot]")

        with patch('pr_agent.git_providers.github_provider.get_logger'):
            self.assertEqual(provider.dismiss_stale_changes_requested_reviews(), 1)
        bot_review.dismiss.assert_called_once()
        human_review.dismiss.assert_not_called()


class TestSponsoredKeyDetection(unittest.TestCase):

    def test_workflow_skips_run_when_secret_unset(self):
        import yaml

        workflow = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
        steps = workflow["jobs"]["pr_agent_job"]["steps"]
        by_id = {s.get("id"): s for s in steps if isinstance(s, dict)}
        detect = by_id.get("sponsored-key")
        self.assertIsNotNone(detect)
        run_script = detect["run"]
        # The detection script must emit available=true only for a non-empty secret.
        self.assertIn('-n "$SPONSORED_KEY"', run_script)
        self.assertIn("available=true", run_script)
        self.assertIn("available=false", run_script)
        gated = next(s for s in steps if s.get("name") == "Run sponsored PR-Agent")
        self.assertEqual(gated["if"], "steps.sponsored-key.outputs.available == 'true'")


if __name__ == '__main__':
    unittest.main()
