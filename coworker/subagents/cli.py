"""`ocw subagent …` — external subagent jobs CLI (token admin, submit, status, MCP)."""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

from .jobs import FINAL_STATUSES


def add_subagent_parser(sub) -> None:
    p = sub.add_parser(
        "subagent", help="external subagent jobs (tokens, submit, status, MCP)"
    )
    g = p.add_subparsers(dest="subcmd")

    # -- token admin (serving machine registry file) ---------------------------
    t = g.add_parser("token", help="mint/list/revoke subagent access tokens")
    t.add_argument("action", choices=("mint", "list", "revoke"))
    t.add_argument("--actor", default="", help="actor the token binds (mint)")
    t.add_argument(
        "--roles",
        default="explore,reviewer",
        help="comma-separated allowed roles (default: explore,reviewer)",
    )
    t.add_argument("--workspace", default="", help="workspace the token is bound to")
    t.add_argument(
        "--scope",
        choices=("readonly", "workspace_write"),
        default="readonly",
        help="permission ceiling (default: readonly)",
    )
    t.add_argument("--label", default="", help="what this token is for")
    t.add_argument("--expires", default="", help="ISO-8601 expiry (optional)")
    t.add_argument("--prefix", default="", help="token prefix to revoke")
    t.add_argument("--db", default="", help="state dir holding the registry")
    t.add_argument("--json", action="store_true")
    t.set_defaults(func=_cmd_token, cmd="subagent-token")

    # -- submit / query -------------------------------------------------------
    def client_cmd(name: str, func, help: str):
        p2 = g.add_parser(name, help=help)
        p2.add_argument("--url", default=os.environ.get("OCW_SUBAGENT_URL", ""))
        p2.add_argument("--token", default=os.environ.get("OCW_SUBAGENT_TOKEN", ""))
        p2.add_argument("--json", action="store_true")
        p2.set_defaults(func=func, cmd=f"subagent-{name}")
        return p2

    p2 = client_cmd("run", _cmd_run, "submit a subagent job")
    p2.add_argument("--role", default="explore")
    p2.add_argument("--task", required=True)
    p2.add_argument("--criteria", default="")
    p2.add_argument("--file", action="append", default=[], dest="files")
    p2.add_argument("--timeout", type=int, default=None, dest="timeout_s")
    p2.add_argument("--wait", action="store_true", help="poll until final status")

    p2 = client_cmd("status", _cmd_status, "show a job's status")
    p2.add_argument("job_id")

    p2 = client_cmd("result", _cmd_result, "show a job's structured result")
    p2.add_argument("job_id")

    p2 = client_cmd("cancel", _cmd_cancel, "cancel a job")
    p2.add_argument("job_id")

    p2 = client_cmd("list", _cmd_list, "list this token's jobs")
    p2.add_argument("--status", default="")

    m = g.add_parser("mcp", help="serve the subagent job surface over MCP on stdio")
    m.add_argument("--url", default=os.environ.get("OCW_SUBAGENT_URL", ""))
    m.add_argument("--token", default=os.environ.get("OCW_SUBAGENT_TOKEN", ""))
    m.set_defaults(func=_cmd_mcp, cmd="subagent-mcp")


# ------------------------------------------------------------------ token cmds


def _cmd_token(args) -> int:
    from ..secrets import state_dir

    from .tokens import SubagentTokenError, SubagentTokens

    tokens = SubagentTokens(
        (Path(args.db).expanduser() if args.db else state_dir())
        / "subagent-tokens.json"
    )
    if args.action == "mint":
        if not args.actor:
            print("error: --actor is required to mint", file=sys.stderr)
            return 1
        try:
            token = tokens.mint(
                args.actor,
                allowed_roles=args.roles,
                workspace=args.workspace,
                permission_ceiling=args.scope,
                label=args.label,
                expires_at=args.expires or None,
            )
        except SubagentTokenError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        print(token)
        print(
            f"# binds actor '{args.actor}' roles={args.roles} scope={args.scope};"
            " shown once — store it in the client's config (OCW_SUBAGENT_TOKEN)",
            file=sys.stderr,
        )
        return 0
    if args.action == "revoke":
        removed = tokens.revoke(args.prefix)
        print(f"revoked {removed} token(s)")
        return 0
    entries = tokens.entries()
    if args.json:
        print(json.dumps(entries, indent=2))
        return 0
    for entry in entries:
        label = f"  ({entry['label']})" if entry.get("label") else ""
        print(
            f"{entry['prefix']}…  {entry['actor']:<14} {entry['permission_ceiling']:<14}"
            f" roles={','.join(entry.get('allowed_roles') or [])}"
            f" ws={entry.get('workspace') or '-'}{label}"
        )
    if not entries:
        print("no tokens")
    return 0


# ------------------------------------------------------------------ job cmds


def _discover_url() -> str:
    from ..teams.cli import _discover_server

    return _discover_server() or ""


def _client(args):
    from .client import SubagentClient

    url = args.url or _discover_url()
    token = args.token or ""
    if not url:
        raise RuntimeError("no server URL: pass --url or set OCW_SUBAGENT_URL")
    if not token:
        raise RuntimeError("no token: pass --token or set OCW_SUBAGENT_TOKEN")
    return SubagentClient(url, token)


def _cmd_run(args) -> int:
    try:
        client = _client(args)
        job = client.submit(
            args.role,
            args.task,
            criteria=args.criteria,
            files=args.files or None,
            timeout_s=args.timeout_s,
        )
        job_id = job.get("job_id", "")
        if args.wait and job_id:
            deadline = time.time() + (args.timeout_s or 600) + 60
            while time.time() < deadline:
                job = client.status(job_id)
                if job.get("status") in FINAL_STATUSES:
                    break
                time.sleep(0.5)
        if args.wait:
            data = client.result(job_id) if job_id else job
            if args.json:
                print(json.dumps(data, indent=2, ensure_ascii=False))
            else:
                res = data.get("result") or {}
                print(f"{data.get('status')}  {job_id}")
                if res.get("summary"):
                    print(res["summary"])
                elif data.get("error"):
                    print(f"error: {data['error']}", file=sys.stderr)
        else:
            print(
                json.dumps(job, indent=2, ensure_ascii=False)
                if args.json
                else f"submitted {job_id} ({job.get('status')})"
            )
    except Exception as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


def _cmd_status(args) -> int:
    try:
        job = _client(args).status(args.job_id)
    except Exception as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(job, indent=2, ensure_ascii=False))
    return 0


def _cmd_result(args) -> int:
    try:
        data = _client(args).result(args.job_id)
    except Exception as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(data, indent=2, ensure_ascii=False))
    else:
        res = data.get("result") or {}
        print(f"job {data.get('job_id')} → {data.get('status')}")
        if res.get("summary"):
            print(res["summary"])
        elif data.get("error"):
            print(f"error: {data['error']}", file=sys.stderr)
    return 0


def _cmd_cancel(args) -> int:
    try:
        job = _client(args).cancel(args.job_id)
    except Exception as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(job, indent=2, ensure_ascii=False))
    return 0


def _cmd_list(args) -> int:
    try:
        data = _client(args).list_jobs(status=args.status or "")
    except Exception as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    jobs = data.get("jobs", data) if isinstance(data, dict) else data
    if args.json:
        print(json.dumps(jobs, indent=2, ensure_ascii=False))
        return 0
    for j in jobs or []:
        print(f"{j.get('job_id')}  {j.get('status'):<16} {j.get('role'):<12} {j.get('task', '')[:60]}")
    if not jobs:
        print("no jobs")
    return 0


def _cmd_mcp(args) -> int:
    from .mcp_server import serve

    url = args.url or _discover_url()
    if not url:
        print("error: no server URL: pass --url or set OCW_SUBAGENT_URL", file=sys.stderr)
        return 1
    if not args.token:
        print("error: no token: pass --token or set OCW_SUBAGENT_TOKEN", file=sys.stderr)
        return 1
    serve(url, args.token)
    return 0
