"""Guard against drift between the fork delta and the upstream structure it rides on.

The fork delta (Nemotron reasoning support, review gate, reviewer-image hardening) is
re-applied on top of upstream commits. Upstream moves freely - e.g. PRReviewer moved
from pr_agent/tools/ to pr_agent/commands/ - and the fork's code and tests must land
in the structure upstream actually ships. These tests fail when that stops being true,
so the next sync surfaces the drift instead of a broken import or a stale key.
"""

import importlib.util
import re
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CONFIG_TOML = ROOT / "pr_agent/settings/configuration.toml"
REFERENCE_PAGE = ROOT / "docs/docs/usage-guide/configuration_reference.md"
REVIEW_WORKFLOW = ROOT / ".github/workflows/pr-agent-review.yaml"

# The fork's own configuration keys. If any of them disappears from
# configuration.toml, or the review gate stops living on PRReviewer, the fork
# delta has drifted away from the merged code and the feature is gone.
FORK_CONFIG_KEYS = {
    ("config", "nemotron_reasoning_models"),
    ("config", "nemotron_reasoning_trigger"),
    ("pr_reviewer", "enable_review_gate"),
}


def _toml_sections():
    with open(CONFIG_TOML, "rb") as f:
        return tomllib.load(f)


def test_fork_keys_exist_in_configuration_toml():
    sections = _toml_sections()
    missing = {
        f"[{section}] {key}"
        for section, key in FORK_CONFIG_KEYS
        if key not in sections.get(section, {})
    }
    assert not missing, (
        f"Fork delta keys vanished from configuration.toml: {sorted(missing)}. "
        "The sync dropped part of the fork delta; re-apply it."
    )


def test_pr_reviewer_lives_where_upstream_puts_it():
    """The tools/ -> commands/ move must not strand the fork's PRReviewer copy.

    The fork delta patches PRReviewer in place. If upstream renames or moves the
    module and the delta is not re-applied at the new path, the fork silently
    loses the review gate.
    """
    reviewer_paths = [
        ROOT / "pr_agent" / "commands" / "pr_reviewer.py",
        ROOT / "pr_agent" / "tools" / "pr_reviewer.py",
    ]
    present = [p for p in reviewer_paths if p.exists()]
    assert len(present) == 1, (
        f"Expected PRReviewer at exactly one of {reviewer_paths}, found "
        f"{[str(p.relative_to(ROOT)) for p in present]}. Upstream moved the "
        "module; re-apply the fork delta at the new path."
    )
    source = present[0].read_text(encoding="utf-8")
    for marker in ("_get_review_gate_decision", "enable_review_gate"):
        assert marker in source, (
            f"{present[0].name} at the current upstream path does not carry the "
            f"review-gate code ({marker!r} missing); the sync dropped the fork delta."
        )


def test_review_gate_is_host_only():
    """A PR comment must not be able to switch on the formal-review gate."""
    spec = importlib.util.spec_from_file_location(
        "config_security", ROOT / "pr_agent" / "config_security.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    from pr_agent.algo.cli_args import CliArgs

    accepted, _ = CliArgs.validate_user_args(["--pr_reviewer.enable_review_gate=true"])
    assert not accepted, (
        "A PR comment can override pr_reviewer.enable_review_gate; the review gate "
        "posts formal reviews with the host's credentials and must stay host-only."
    )
    assert module.is_repo_host_only_key("pr_reviewer", "enable_review_gate"), (
        "pr_reviewer.enable_review_gate is not host-only for repository settings."
    )


def test_sponsor_detection_gates_the_sponsored_run():
    """The fork's CI must skip the sponsored PR-Agent run when the key secret is unset.

    Upstream's workflow assumes QODO_SPONSORSHIP_LLM_KEY exists (Qodo provides it);
    the fork does not have that secret, so the fork delta adds a detection step and
    gates the run on it. If a sync drops the guard, every PR check fails with a
    dummy-key gateway error.
    """
    import yaml

    workflow = yaml.safe_load(REVIEW_WORKFLOW.read_text(encoding="utf-8"))
    steps = workflow["jobs"]["pr_agent_job"]["steps"]
    by_id = {step.get("id"): step for step in steps if isinstance(step, dict)}
    detect = by_id.get("sponsored-key")
    assert detect is not None, (
        "The 'Detect sponsored key' step is missing from pr-agent-review.yaml; "
        "the fork's skip-on-unset-secret guard was dropped by the sync."
    )
    assert "QODO_SPONSORSHIP_LLM_KEY" in detect["env"]["SPONSORED_KEY"]
    run = next(step for step in steps if step.get("name") == "Run sponsored PR-Agent")
    assert run["if"] == "steps.sponsored-key.outputs.available == 'true'", (
        "The sponsored PR-Agent run is no longer gated on the sponsor-key "
        "detection output."
    )


def test_config_reference_documents_fork_keys():
    """The generated reference page must list the fork's keys, matching the TOML."""
    page = REFERENCE_PAGE.read_text(encoding="utf-8")
    documented = set(re.findall(r"^\| `([^`]+)` \|", page, re.MULTILINE))
    for section, key in FORK_CONFIG_KEYS:
        assert key in documented, (
            f"{section}.{key} is in configuration.toml but missing from "
            "docs/docs/usage-guide/configuration_reference.md; run "
            "scripts/generate_config_reference.py and commit the page."
        )
