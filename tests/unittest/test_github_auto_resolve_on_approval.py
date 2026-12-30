"""Tests for github.auto_resolve_own_threads_on_approval.

Verifies that when the flag is enabled and pr-agent submits an APPROVED review,
only the bot's own unresolved review threads are resolved; human-authored and
already-resolved threads are untouched, and non-approval events never resolve.
"""

import json
from types import SimpleNamespace

import pytest
from github import GithubException

from pr_agent.git_providers import github_provider as gh_module
from pr_agent.git_providers.github_provider import GithubProvider


class _FakeRequester:
    """Records GraphQL calls and returns canned responses in order."""

    def __init__(self, responses):
        self.calls = []
        self._responses = list(responses)

    graphql_url = "/graphql"

    def requestJson(self, method, url, input=None):
        self.calls.append((method, url, input))
        response = self._responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response

    def graphql_query(self, query, variables):
        self.calls.append(("query", query, variables))
        response = self.requestJson("POST", "/graphql", input={"query": query, "variables": variables})
        data = json.loads(response[2])
        if data.get("errors"):
            raise GithubException(400, data, {})
        return {}, data


def _make_threads_response(threads):
    return (
        200,
        {},
        json.dumps({
            "data": {"repository": {"pullRequest": {"reviewThreads": {
                "pageInfo": {"hasNextPage": False, "endCursor": None},
                "nodes": threads,
            }}}},
        }),
    )


def _make_resolve_response(is_resolved=True, errors=None):
    body = {"data": {"resolveReviewThread": {"thread": {"isResolved": is_resolved}}}}
    if errors:
        body["errors"] = errors
    return (200, {}, json.dumps(body))


def _comment(node_id, login):
    return SimpleNamespace(node_id=node_id, user=SimpleNamespace(login=login), body="finding")


def _make_provider(review_state, threads, resolve_responses, comments, flag):
    requester = _FakeRequester(list(resolve_responses))
    pr = SimpleNamespace(
        create_review=lambda body=None, event=None, commit=None, comments=None: SimpleNamespace(
            state=review_state, user=SimpleNamespace(login="pr-agent[bot]")
        ),
        get_comments=lambda: comments,
    )
    provider = GithubProvider.__new__(GithubProvider)
    provider.repo = "owner/repo"
    provider.pr_num = 42
    provider.base_url = "https://api.github.com"
    provider.pr = pr
    provider.github_client = SimpleNamespace(_Github__requester=requester)
    provider._agent_login = lambda: "pr-agent[bot]"
    provider.is_comment_authored_by_pr_agent = lambda comment: getattr(
        getattr(comment, "user", None), "login", None
    ) == "pr-agent[bot]"
    monkey_settings = SimpleNamespace(github=SimpleNamespace(auto_resolve_own_threads_on_approval=flag))
    return provider, requester, monkey_settings


BOT_THREAD = {
    "id": "PRRT_bot",
    "isResolved": False,
    "comments": {"nodes": [{"id": "PRR_bot_root"}]},
}
HUMAN_THREAD = {
    "id": "PRRT_human",
    "isResolved": False,
    "comments": {"nodes": [{"id": "PRR_human_root"}]},
}
RESOLVED_BOT_THREAD = {
    "id": "PRRT_resolved",
    "isResolved": True,
    "comments": {"nodes": [{"id": "PRR_resolved_root"}]},
}
ALL_COMMENTS = [
    _comment("PRR_bot_root", "pr-agent[bot]"),
    _comment("PRR_human_root", "alice"),
    _comment("PRR_resolved_root", "pr-agent[bot]"),
]


def _patch_settings(monkeypatch, settings):
    monkeypatch.setattr(gh_module, "get_settings", lambda *a, **kw: settings)


def test_flag_false_does_not_resolve_threads(monkeypatch):
    provider, requester, settings = _make_provider(
        "APPROVED", [BOT_THREAD], [_make_resolve_response()], ALL_COMMENTS, flag=False
    )
    _patch_settings(monkeypatch, settings)

    assert provider.create_review(event="APPROVE") is True
    assert requester.calls == []


def test_flag_true_approve_resolves_only_bot_authored_open_threads(monkeypatch):
    provider, requester, settings = _make_provider(
        "APPROVED",
        [BOT_THREAD, HUMAN_THREAD, RESOLVED_BOT_THREAD],
        [_make_threads_response([BOT_THREAD, HUMAN_THREAD, RESOLVED_BOT_THREAD]),
         _make_resolve_response()],
        ALL_COMMENTS,
        flag=True,
    )
    _patch_settings(monkeypatch, settings)

    assert provider.create_review(event="APPROVE") is True

    thread_query = next(c for c in requester.calls if c[0] == "query")
    assert "reviewThreads" in thread_query[1]
    mutation_calls = [
        c for c in requester.calls
        if c[0] == "POST" and "resolveReviewThread" in c[2]["query"]
    ]
    assert len(mutation_calls) == 1
    assert 'threadId: "PRRT_bot"' in mutation_calls[0][2]["query"]
    assert "PRRT_human" not in mutation_calls[0][2]["query"]


def test_flag_true_changes_requested_does_not_resolve(monkeypatch):
    provider, requester, settings = _make_provider(
        "CHANGES_REQUESTED", [BOT_THREAD], [_make_resolve_response()], ALL_COMMENTS, flag=True
    )
    _patch_settings(monkeypatch, settings)

    assert provider.create_review(event="REQUEST_CHANGES") is True
    assert requester.calls == []


def test_flag_true_commented_does_not_resolve(monkeypatch):
    provider, requester, settings = _make_provider(
        "COMMENTED", [BOT_THREAD], [_make_resolve_response()], ALL_COMMENTS, flag=True
    )
    _patch_settings(monkeypatch, settings)

    assert provider.create_review(event="COMMENT") is True
    assert requester.calls == []


def test_graphql_error_does_not_fail_approval(monkeypatch):
    provider, requester, settings = _make_provider(
        "APPROVED",
        [BOT_THREAD],
        [_make_threads_response([BOT_THREAD]),
         _make_resolve_response(errors=[{"message": "Must have push access to resolve"}])],
        ALL_COMMENTS,
        flag=True,
    )
    _patch_settings(monkeypatch, settings)

    assert provider.create_review(event="APPROVE") is True


def test_auto_approve_resolves_own_threads_when_flag_enabled(monkeypatch):
    provider, requester, settings = _make_provider(
        "APPROVED",
        [BOT_THREAD],
        [_make_threads_response([BOT_THREAD]), _make_resolve_response()],
        ALL_COMMENTS,
        flag=True,
    )
    _patch_settings(monkeypatch, settings)
    provider._pr_revision_loaded = ("aaa111", "base-sha", 3)
    provider._get_pr = lambda: SimpleNamespace(
        head=SimpleNamespace(sha="aaa111"), base=SimpleNamespace(sha="base-sha")
    )
    provider._get_repo = lambda: SimpleNamespace(get_commit=lambda sha: SimpleNamespace(sha=sha))

    assert provider.auto_approve() is True
    mutation_calls = [
        c for c in requester.calls
        if c[0] == "POST" and "resolveReviewThread" in c[2]["query"]
    ]
    assert len(mutation_calls) == 1
    assert 'threadId: "PRRT_bot"' in mutation_calls[0][2]["query"]


def test_approval_succeeds_when_thread_enumeration_raises(monkeypatch):
    provider, requester, settings = _make_provider(
        "APPROVED",
        [BOT_THREAD],
        [GithubException(403, {"message": "forbidden"}, {})],
        ALL_COMMENTS,
        flag=True,
    )
    _patch_settings(monkeypatch, settings)

    assert provider.create_review(event="APPROVE") is True


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
