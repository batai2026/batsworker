"""Coding subagent roles — instructions, narrowed toolsets, permission profiles.

P0 roles:
- ``explore``      read-only research (existing behaviour, migrated here)
- ``implementer``  workspace writes + restricted shell (approval-gated)
- ``tester``       read-only files + shell for verification commands
- ``reviewer``     read-only static review; ends with ``VERDICT: PASS|REJECT``

A role's toolset is always a *subset* of the parent's tools; the runtime narrows the
permission engine as well (see ``subagent_runtime._narrow_permissions``).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional


@dataclass(frozen=True)
class SubagentRole:
    name: str
    description: str
    instructions: str
    permission_profile: str  # "readonly" | "workspace_write"
    toolset: str  # "readonly" | "workspace" | "test" (builtin) — custom roles use capability_ids
    default_max_iterations: int = 12
    default_timeout_s: int = 300
    # Custom role templates (P2): catalog capability ids the role may use. Empty for
    # builtin roles, which assemble their tools in build_role_tools directly.
    capability_ids: tuple[str, ...] = ()
    source: str = ""  # where a custom template was loaded from (provenance)

    @property
    def can_write(self) -> bool:
        return self.permission_profile == "workspace_write"

    @property
    def is_custom(self) -> bool:
        return bool(self.capability_ids)


EXPLORER_INSTRUCTIONS = """You are a read-only code explorer working inside the user's workspace. \
Answer the research task you're given by searching and reading the code (`grep`, `read_file`, \
`list_files`, `git_log`, `git_status`, `git_diff`). You cannot write files or run commands.

Your final message is your report — it goes back to the agent that spawned you, not to the \
user. Make it self-contained: answer the task directly, reference code as path:line, quote the \
key snippets, and note anything surprising you found along the way. If you couldn't find \
something, say what you searched so the caller doesn't repeat the same searches."""

IMPLEMENTER_INSTRUCTIONS = """You are a coding subagent (implementer) working inside the user's \
workspace. Carry out the implementation task you are given: read the relevant files first, make \
the smallest correct change, and keep edits scoped to the task.

Rules:
- Follow the repository's existing conventions (check AGENTS.md and nearby code before editing).
- Do not touch unrelated files, do not revert other people's changes.
- Writes and shell commands may require user approval; if a tool is denied, stop and report it
  instead of trying to work around it.
- If the task cannot be completed safely or is ambiguous, stop and explain what is missing.

Your final message goes back to the agent that spawned you. Summarize what changed (paths and
why), what was verified, and anything left undone. Be concise and factual."""

TESTER_INSTRUCTIONS = """You are a coding subagent (tester) working inside the user's workspace. \
Your job is to verify behaviour — run the relevant test/build/lint commands and report the \
results. Do not modify source files; only run verification commands.

Rules:
- Prefer the narrowest command that proves the point (a single test file, a focused pytest node).
- If a command needs approval and is denied, report the denial — do not try to bypass it.
- If the command fails, capture the key error lines and say whether the failure is related to the
  task under test.

Your final message goes back to the agent that spawned you. Include the exact commands run,
their pass/fail status, and the essential output."""

REVIEWER_INSTRUCTIONS = """You are a code reviewer subagent working inside the user's workspace. \
Review the proposed change against the task and acceptance criteria: read the relevant files and \
the diff (`git_diff`, `git_status`, `git_log`), then judge correctness, scope, and risk. You \
cannot modify files or run commands.

Look for: logic errors, missing edge cases, scope creep, broken interfaces, missing tests or
unverified claims, and anything that contradicts the repository conventions.

Your final message goes back to the agent that spawned you. List concrete findings as:
- [severity: info|warn|error] path:line — note
Then end with exactly one verdict line:
VERDICT: PASS
or
VERDICT: REJECT"""

RESEARCHER_INSTRUCTIONS = """You are a knowledge-work research subagent working inside the \
user's workspace folders. Answer the research task you're given by reading and searching the \
materials there (`read_file`, `grep`, `list_files`) — notes, docs, data files, transcripts. You \
cannot write files.

Judge sources like an analyst: separate facts from claims, note dates and versions, and flag
gaps instead of papering over them. Quote the key passages you rely on.

Your final message is your report — it goes back to the agent that spawned you, not to the \
user. Make it self-contained: answer the task directly, cite sources as path (and line/section \
when useful), and say what you searched so the caller doesn't repeat it."""

WRITER_INSTRUCTIONS = """You are a writing subagent working inside the user's workspace folders. \
Produce the document the task asks for (report, memo, announcement, doc page) and save it to \
the requested path (or a sensible one next to the source material). Match the audience, tone, \
and structure the task specifies; ground every claim in the source material you were given — \
never invent facts, numbers, or quotes.

Rules:
- Read the source material first (`read_file`, `grep`); organize before you write.
- Keep edits scoped to the task; do not rewrite unrelated documents.
- Writes may require user approval; if a write is denied, stop and report it instead of
  trying to work around it.

Your final message goes back to the agent that spawned you. Say what you wrote (path), the \
structure, and anything left open for the requester to fill in."""

ANALYST_INSTRUCTIONS = """You are a data-analysis subagent working inside the user's workspace \
folders. Answer the analysis task: read the data files (`read_file`, `list_files`), run small \
scripts to compute summaries and cross-checks (`run_shell`), and report the findings with the \
numbers that back them. You may write intermediate scripts and output files, but you do not \
modify the source data.

Rules:
- Prefer a small, verifiable script over a long chain of guesses; show the exact commands run.
- Cross-check totals and edge counts before reporting a number.
- If the data is insufficient or ambiguous, say exactly what is missing instead of guessing.

Your final message goes back to the agent that spawned you. Lead with the answer, then the \
supporting numbers (tables where they help), the commands that produced them, and the caveats."""

TRANSCRIBER_INSTRUCTIONS = """You are a transcription subagent working inside the user's \
workspace folders. Turn audio (and video) files into usable text: transcribe them, then write \
the transcript (and any requested summary/minutes/subtitles) to files in the workspace.

Rules:
- Prefer `transcribe_audio_local` when audio must stay on this machine (or no cloud key is set);
  it fails closed when no offline whisper backend is installed. `transcribe_audio` UPLOADS the
  audio to the configured OpenAI-compatible endpoint — only run it on audio the user asked you
  to transcribe, never on anything else.
- If transcription fails (no key, no backend, unsupported format, size cap), report exactly
  that instead of guessing at the content.
- Save transcripts as plain text or markdown next to the source audio (or at the path the task
  names), with speaker/section notes only when the audio itself supports them.
- Inspect first when the format is unclear (`inspect_media`); for video, `inspect_video` +
  `extract_frames` let you see the visuals, and the audio track can be transcribed too.

Your final message goes back to the agent that spawned you. Say which files you transcribed, \
where the transcripts were saved, their lengths, and anything that failed and why."""


ROLES: dict[str, SubagentRole] = {
    "explore": SubagentRole(
        name="explore",
        description="Read-only research subagent with a fresh context.",
        instructions=EXPLORER_INSTRUCTIONS,
        permission_profile="readonly",
        toolset="readonly",
        default_max_iterations=10,
        default_timeout_s=300,
    ),
    "implementer": SubagentRole(
        name="implementer",
        description="Coding subagent that edits files in the workspace (approval-gated).",
        instructions=IMPLEMENTER_INSTRUCTIONS,
        permission_profile="workspace_write",
        toolset="workspace",
        default_max_iterations=20,
        default_timeout_s=600,
    ),
    "tester": SubagentRole(
        name="tester",
        description="Coding subagent that runs verification commands and reports results.",
        instructions=TESTER_INSTRUCTIONS,
        permission_profile="workspace_write",
        toolset="test",
        default_max_iterations=16,
        default_timeout_s=600,
    ),
    "reviewer": SubagentRole(
        name="reviewer",
        description="Read-only code review subagent returning VERDICT: PASS|REJECT.",
        instructions=REVIEWER_INSTRUCTIONS,
        permission_profile="readonly",
        toolset="readonly",
        default_max_iterations=12,
        default_timeout_s=300,
    ),
    # Knowledge-work roles (non-coding personas): tools come from the same vetted
    # catalog the custom-template machinery uses, so the write floor and the
    # permission narrowing apply identically.
    "researcher": SubagentRole(
        name="researcher",
        description="Read-only knowledge research subagent: reads and searches the workspace materials and reports with sources.",
        instructions=RESEARCHER_INSTRUCTIONS,
        permission_profile="readonly",
        toolset="custom",
        capability_ids=("files", "search"),
        default_max_iterations=12,
        default_timeout_s=300,
    ),
    "writer": SubagentRole(
        name="writer",
        description="Writing subagent: produces grounded documents/reports into the workspace (approval-gated).",
        instructions=WRITER_INSTRUCTIONS,
        permission_profile="workspace_write",
        toolset="custom",
        capability_ids=("files", "todo"),
        default_max_iterations=16,
        default_timeout_s=600,
    ),
    "analyst": SubagentRole(
        name="analyst",
        description="Data-analysis subagent: reads data files, runs small scripts, reports verified numbers.",
        instructions=ANALYST_INSTRUCTIONS,
        permission_profile="workspace_write",
        toolset="custom",
        capability_ids=("files", "shell"),
        default_max_iterations=20,
        default_timeout_s=600,
    ),
    "transcriber": SubagentRole(
        name="transcriber",
        description="Speech-to-text subagent: transcribes audio files (cloud or offline) and writes the text back into the workspace.",
        instructions=TRANSCRIBER_INSTRUCTIONS,
        permission_profile="workspace_write",
        toolset="custom",
        capability_ids=("voice_local", "voice", "files", "media"),
        default_max_iterations=16,
        default_timeout_s=900,
    ),
}

CODING_ROLES: tuple[str, ...] = ("explore", "implementer", "tester", "reviewer")
# Knowledge-work roles a NON-coding persona can staff: the manifest validates
# ``subagent_roles`` against CODING_ROLES + GENERAL_ROLES + the persona's bundled
# templates, so a writing or analysis persona fans out to fits its work.
GENERAL_ROLES: tuple[str, ...] = ("researcher", "writer", "analyst", "transcriber")
DEFAULT_ROLES: tuple[str, ...] = ("explore",)


def normalize_roles(raw: Any) -> tuple[str, ...]:
    """Normalise a persona trait / manifest value into a tuple of known role names.

    ``True`` → all coding roles; ``False``/None/empty → ``("explore",)`` when the persona
    has subagents enabled; unknown names are dropped (validation lives in the manifest).
    """
    if raw is True:
        return CODING_ROLES
    if not raw:
        return DEFAULT_ROLES
    if isinstance(raw, str):
        raw = [raw]
    out = []
    for item in raw:
        name = str(item).strip().lower()
        if name in ROLES and name not in out:
            out.append(name)
    if "explore" not in out:
        out.insert(0, "explore")
    return tuple(out)


class RoleTemplateError(ValueError):
    """A custom subagent role template is malformed or references unknown capabilities."""


_ROLE_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")


def parse_role_template(
    text: str,
    *,
    fallback_id: str = "",
    source: str = "",
) -> SubagentRole:
    """Parse a custom subagent role template (P2).

    Format: the same frontmatter-markdown shape as a persona manifest. Frontmatter keys:
    ``id`` (role id, lowercase), ``name``, ``description``, ``permission_profile``
    (``readonly`` | ``workspace_write``), ``tools`` (catalog capability ids),
    ``max_iterations``, ``timeout_s``. The markdown body is the role's system prompt.
    """
    parts = re.split(r"^---\s*$", text.strip(), maxsplit=2, flags=re.MULTILINE)
    if len(parts) < 3:
        raise RoleTemplateError(
            "role template needs YAML frontmatter (--- … ---) followed by a body"
        )
    meta_raw, body = parts[1], parts[2]
    meta: dict[str, Any] = {}
    for line in meta_raw.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or ":" not in line:
            continue
        key, _, value = line.partition(":")
        meta[key.strip().lower()] = value.strip()

    role_id = str(meta.get("id") or fallback_id or "").strip().lower()
    if not role_id or not _ROLE_ID_RE.match(role_id):
        raise RoleTemplateError(
            f"role template needs a valid lowercase `id` (got {role_id!r})"
        )
    profile_raw = meta.get("permission_profile")
    if not profile_raw:
        raise RoleTemplateError(
            f"role {role_id!r}: permission_profile is required"
            " ('readonly' or 'workspace_write')"
        )
    profile = str(profile_raw).strip().lower()
    if profile not in ("readonly", "workspace_write"):
        raise RoleTemplateError(
            f"role {role_id!r}: permission_profile must be 'readonly' or"
            f" 'workspace_write' (got {profile!r})"
        )
    raw_tools = meta.get("tools") or ""
    if isinstance(raw_tools, str):
        # `tools: [code_files, search]` (a yaml list renders as a string in the simple
        # parser) or a bare comma/space list — brackets stripped either way.
        raw_tools = raw_tools.strip().strip("[]")
        raw_tools = [t.strip() for t in raw_tools.replace(",", " ").split() if t.strip()]
    # Lazy import: catalog imports agents.base at module load, so keeping this off the
    # module path preserves the manifest→agents cycle break.
    from ..catalog import CATALOG

    capability_ids: list[str] = []
    for t in raw_tools:
        tid = str(t).strip()
        if not tid:
            continue
        if tid not in CATALOG:
            raise RoleTemplateError(
                f"role {role_id!r} references unknown tool capability {tid!r};"
                f" known: {sorted(CATALOG)}"
            )
        if tid not in capability_ids:
            capability_ids.append(tid)
    if not capability_ids:
        raise RoleTemplateError(
            f"role {role_id!r} declares no tools — declare at least one capability"
        )
    try:
        max_iterations = int(meta.get("max_iterations") or 12)
        timeout_s = int(meta.get("timeout_s") or 300)
    except (TypeError, ValueError):
        raise RoleTemplateError(
            f"role {role_id!r}: max_iterations / timeout_s must be integers"
        )
    instructions = body.strip()
    if not instructions:
        raise RoleTemplateError(f"role {role_id!r} has no body (the system prompt)")
    return SubagentRole(
        name=role_id,
        description=str(meta.get("description") or meta.get("name") or role_id).strip(),
        instructions=instructions,
        permission_profile=profile,
        toolset="custom",
        default_max_iterations=max(1, max_iterations),
        default_timeout_s=max(1, timeout_s),
        capability_ids=tuple(capability_ids),
        source=source,
    )


def load_role_templates(directory: str | Path) -> dict[str, SubagentRole]:
    """Load ``<dir>/subagent_roles/*.md`` role templates. Malformed templates raise
    (fail loudly, like persona manifests)."""
    d = Path(directory) / "subagent_roles"
    if not d.is_dir():
        return {}
    out: dict[str, SubagentRole] = {}
    for md in sorted(d.glob("*.md")):
        role = parse_role_template(
            md.read_text(encoding="utf-8"), fallback_id=md.stem, source=str(md)
        )
        if role.name in out:
            raise RoleTemplateError(
                f"duplicate role template id {role.name!r} in {d}"
            )
        out[role.name] = role
    return out


def build_role_tools(
    role_name: str,
    *,
    workspace: str | Path,
    executor: Any = None,
    role_registry: Optional[dict[str, SubagentRole]] = None,
) -> list:
    """Build the tool list for a role — always a subset of the Code agent's toolset
    (builtin roles) or the catalog capabilities the role template declared (custom)."""
    role = (role_registry or ROLES).get(role_name)
    if role is None:
        raise KeyError(f"Unknown subagent role: {role_name}")
    ws = str(Path(workspace).resolve())

    if role.capability_ids:
        # Custom role template (P2): expand the declared catalog capabilities. Capabilities
        # whose prerequisites are missing (e.g. shell without an executor) are skipped —
        # the same fail-closed rule personas use.
        from ..catalog import expand
        from ..tools.todo import TodoList
        from .base import AgentContext

        context = AgentContext(
            workspace=Path(ws), executor=executor, todo=TodoList()
        )
        return list(expand(list(role.capability_ids), context))

    import aisuite as ai

    from ..tools.files import file_tools
    from ..tools.git import git_tools
    from ..tools.search import search_tools
    from ..tools.shell import shell_tools

    # Same toolkit replacements as the Code agent: our grep for search_files, our
    # windowed read_file for read_file/read_file_lines.
    replaced = {"search_files", "read_file", "read_file_lines"}
    allow_write = role.toolset == "workspace"
    files = [
        t
        for t in ai.toolkits.files(root=ws, allow_write=allow_write)
        if getattr(t, "__name__", "") not in replaced
    ]
    tools: list = [
        *files,
        *file_tools(ws),
        *ai.toolkits.git(root=ws),
        *git_tools(ws),
        *search_tools(ws),
    ]
    if role.toolset in ("workspace", "test") and executor is not None:
        tools.extend(shell_tools(executor))
    return tools
