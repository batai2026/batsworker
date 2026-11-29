"""Keep `docs/security/external-findings.md` anchored to a repo that still backs it.

The page exists because two findings point at a host this repo does not own, so
nothing in the code can close them. That makes the page's *evidence* load-bearing:
if a cited file disappears, or if the specific provider builder our argument quotes
stops refusing to run without a key, the page's claim ("auth here costs us nothing")
silently becomes untrue while the page goes on asserting it.

Every assertion here was checked against a deliberately broken tree — see the
mutation harness that ran before this landed. Three of the first five mutations
survived the initial version of this file, which is why the checks are shaped the way
they are: `"if not api_key:" in source` passed while the guard it was meant to
protect had been replaced by `if False:`, because a second builder in the same file
happens to contain the same line. A check has to name the thing it means.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
DOC = REPO_ROOT / "docs" / "security" / "external-findings.md"
REGISTRY = REPO_ROOT / "coworker" / "providers" / "registry.py"
NET_TRUST = REPO_ROOT / "coworker" / "net_trust.py"

# Backtick-quoted repo-relative paths, e.g. `coworker/net_trust.py`.
ANCHOR_RE = re.compile(
    r"`((?:coworker|scripts|docs|tests|surfaces)/[^`\s]+?\.(?:py|md|json|tsx?|toml|ya?ml))`"
)

# The two files the page's argument actually stands on. A count of anchors is not
# enough — the page is worthless if it cites the wrong files.
REQUIRED_ANCHORS = ("coworker/net_trust.py", "coworker/providers/registry.py")

# The guard as a contiguous snippet: the `if`, the raise, and the vendor-named
# message, bound to one specific builder (asserted inside that builder's body below).
NO_KEY_GUARD_RE = re.compile(
    r"if not api_key:\s*\n"
    r"\s*raise RuntimeError\(\s*\n"
    r'\s*f"No \{vendor\} API key configured',
)


def _function_body(source: str, name: str) -> str:
    """Source slice of one top-level function, up to the next top-level `def`."""
    start = re.search(rf"^def {re.escape(name)}\(", source, re.MULTILINE)
    assert start, f"def {name}( not found in registry.py"
    rest = source[start.end() :]
    nxt = re.search(r"^(?:def |class |@)", rest, re.MULTILINE)
    return rest[: nxt.start()] if nxt else rest


@pytest.fixture(scope="module")
def doc_text() -> str:
    return DOC.read_text(encoding="utf-8")


def test_doc_exists(doc_text: str) -> None:
    assert doc_text.strip(), "external-findings.md is empty"


def test_every_cited_path_still_exists(doc_text: str) -> None:
    anchors = ANCHOR_RE.findall(doc_text)
    assert anchors, "page cites no repo paths at all — the evidence links are gone"
    missing = sorted({a for a in anchors if not (REPO_ROOT / a).is_file()})
    assert not missing, f"page cites paths that no longer exist: {missing}"


def test_page_cites_the_two_source_files_its_argument_rests_on(doc_text: str) -> None:
    """A page reduced to prose, or pointing at the wrong files, must not pass."""
    missing = [a for a in REQUIRED_ANCHORS if f"`{a}`" not in doc_text]
    assert not missing, f"page no longer cites {missing} — its evidence is gone"


def test_host_is_still_named_where_the_page_says_it_is(doc_text: str) -> None:
    """'The host is named in our own source' is a claim about net_trust.py."""
    assert "deepseek.example.com:8443" in doc_text
    source = NET_TRUST.read_text(encoding="utf-8")
    assert "deepseek.example.com:8443" in source, (
        "net_trust.py no longer names the endpoint; the page's justification "
        "(we mention this host because our TLS setup was built around it) is stale"
    )


def test_client_still_refuses_to_call_a_provider_without_a_key(doc_text: str) -> None:
    """The whole ask rests on: enabling auth on the endpoint costs us nothing.

    That is only true while our client already sends a key or fails fast — on the
    OpenAI-compatible builder that this endpoint is reached through.
    """
    assert "coworker/providers/registry.py" in doc_text
    body = _function_body(REGISTRY.read_text(encoding="utf-8"), "_openai_compat")
    assert NO_KEY_GUARD_RE.search(body), (
        "the no-key guard is gone from _openai_compat, or the vendor-named error was "
        "disconnected from it; re-check whether our client still sends a key before "
        "repeating 'this costs us zero'"
    )


def test_both_findings_are_still_tracked_on_the_page(doc_text: str) -> None:
    """The table is what an operator scans; a bare mention elsewhere is not tracking."""
    for finding_id, severity in {"F-39887462": "high", "F-4ad7ae67": "low"}.items():
        assert re.search(rf"`{finding_id}`\s*\|\s*{severity}", doc_text), (
            f"{finding_id} ({severity}) is no longer in the findings table"
        )


def test_page_keeps_a_runnable_probe_and_a_pass_criterion(doc_text: str) -> None:
    """The fix is only checkable via the probe; losing it makes the page unfalsifiable."""
    assert "curl" in doc_text
    # A copy-pasteable request, not just prose about one.
    assert "-X POST https://deepseek.example.com:8443/v1/chat/completions" in doc_text, (
        "the probe command is no longer runnable — strip the request and the page "
        "can only be believed, not tested"
    )
    # pytest's own summary contains "401 passed", so a bare `"401" in text` is green
    # no matter what (found by mutation). Assert the criterion sentence instead.
    assert re.search(r"returns \*\*401\*\*", doc_text), (
        "the 'fixed = 401' criterion is gone; without it 'done' is unfalsifiable"
    )
