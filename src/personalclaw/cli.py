"""PersonalClaw CLI — personal AI agent.

Commands:
    personalclaw chat -m "message"    Send one message to the running gateway's chat
    personalclaw chat                 Chat with your assistant through the running gateway
    personalclaw gateway              Start the PersonalClaw server (dashboard + channels)
    personalclaw gateway --seed NAME  Populate $PERSONALCLAW_HOME from a fixture, then start
    personalclaw status               Show runtime stats
    personalclaw update               Update PersonalClaw via git fetch + rebuild
    personalclaw cron list|add|remove Manage scheduled jobs
    personalclaw spawn run "task"     Spawn a background subagent
    personalclaw spawn list           List subagents
    personalclaw learn add|list|remove Save and manage learned corrections
    personalclaw app new --list-types  Provider types you can scaffold an app for
    personalclaw app new NAME --type T Scaffold an installable app
    personalclaw setup                Interactive credential setup
    personalclaw doctor               Verify setup
"""

# Ensure SSL certs are found before any library caches its SSL context.
# The ``personalclaw`` entry-point (console_scripts) bypasses ``__main__.py``,
# so we must run this here as well.
from personalclaw._ssl_compat import _ensure_ssl_certs

_ensure_ssl_certs()

import argparse
import asyncio
import contextlib
import errno
import io
import logging
import os
import stat
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any

from personalclaw import __version__, log_sinks
from personalclaw.cli_output import print_json
from personalclaw.config import AppConfig, config_dir
from personalclaw.config.loader import resolve_config_dir
from personalclaw.constants import BANNER
from personalclaw.security import terminal_text
from personalclaw.seed import seed_cmd


def _resolve_gateway_args(args: argparse.Namespace) -> dict:
    """Resolve the kwargs for `_gateway()` from parsed CLI args.

    Expands the `--test-mode` bundle (with explicit-flag-wins override
    semantics) and enforces the `--approval yolo` safety rail. On rail
    violation, prints a message to stderr and calls `sys.exit(2)`.
    Returned dict is safe to splat directly into `_gateway()`.
    """
    port = getattr(args, "port", None)
    json_ready = getattr(args, "json_ready", False)
    approval = getattr(args, "approval", None)
    no_open = getattr(args, "no_open", False)
    if getattr(args, "test_mode", False):
        # Bundle defaults; explicit flags above take precedence (they are
        # already populated in the locals when the user passed them).
        if port is None:
            port = "auto"
        if approval is None:
            approval = "reads"
        json_ready = True
        no_open = True

    # Validate --port at parse time so a typo (e.g. `--port AUTO`, `--port abc`,
    # `--port 99999`) fails fast with a clear message instead of crashing
    # mid-startup at `int(self._port_override)` after services are partially
    # initialized.
    if port is not None:
        if str(port).lower() == "auto":
            port = "auto"  # canonicalize for downstream comparisons
        else:
            try:
                port_int = int(port)
            except ValueError:
                print(
                    f"--port must be an integer or 'auto', got {port!r}.",
                    file=sys.stderr,
                )
                sys.exit(2)
            if not 1 <= port_int <= 65535:
                print(
                    f"--port {port_int} out of range (1..65535).",
                    file=sys.stderr,
                )
                sys.exit(2)
            port = str(port_int)

    if approval == "yolo":
        from personalclaw.config.loader import default_config_dir, home_override, uses_default_home

        if home_override() is None:
            print(
                "--approval yolo refused: PERSONALCLAW_HOME must be explicitly set "
                "to an isolated path (not the default ~/.personalclaw).",
                file=sys.stderr,
            )
            sys.exit(2)
        # Asked of the resolver, not of the variable: an override it refuses (a system
        # directory) runs the gateway on the main home, whatever the variable says.
        try:
            on_main_home = uses_default_home()
            main_home = default_config_dir().resolve()
        except OSError as exc:
            print(
                "--approval yolo refused: failed to resolve PERSONALCLAW_HOME: "
                f"{terminal_text(str(exc))}",
                file=sys.stderr,
            )
            sys.exit(2)
        if on_main_home:
            print(
                "--approval yolo refused: PERSONALCLAW_HOME resolves to the main "
                f"gateway home ({main_home}). Set PERSONALCLAW_HOME to an isolated "
                "path before re-running.",
                file=sys.stderr,
            )
            sys.exit(2)

    return {
        "no_dashboard": getattr(args, "headless", False),
        "no_crons": getattr(args, "no_crons", False),
        "no_open": no_open,
        "port_override": port,
        "json_ready": json_ready,
        "approval_mode": approval,
        # A recovery lever. Deliberately NOT part of the --test-mode bundle: a harness
        # that ran with no app layer would pass while the layer it never loaded was broken.
        "safe_surfaces": getattr(args, "safe_surfaces", False),
    }


# Commands that resolve a model — chat or embedding — IN THIS PROCESS, and so must bootstrap
# the installed provider apps first: the same provider init the gateway runs at boot (see
# ``providers.loader.bootstrap_cli_providers``). Every model provider is an app (the bundled
# default model and ``ollama-models`` included), so a command left out of this set cannot
# reach one.
#
# * the eval family builds real chat/embedding providers;
# * ``consolidate`` runs model extraction and embeds what it stores;
# * ``learn`` / ``memory`` size their vector store by probing the bound embedding model;
# * ``doctor``'s Provider Health lists the registry, which is empty until this runs (``--paths``
#   lists folders alone, and an agent asks it from its sandbox, where no app can be set up).
#
# Excluded: ``eval-harvest`` (reads terminal runs, resolves no live provider) and the gateway
# clients ``chat`` / ``run`` / ``spawn``, whose turns resolve inside the gateway.
_PROVIDER_BOOTSTRAP_COMMANDS = frozenset(
    {
        "eval",
        "judge-bench",
        "study",
        "ablation",
        "eval-gate",
        "retrieval-eval",
        "consolidate",
        "learn",
        "memory",
        "doctor",
    }
)


def _sets_up_apps(args: argparse.Namespace) -> bool:
    """Whether this command resolves a model here, so the installed apps are set up first.
    ``doctor --paths`` lists folders alone."""
    only_paths = args.command == "doctor" and getattr(args, "paths", False)
    return args.command in _PROVIDER_BOOTSTRAP_COMMANDS and not only_paths


#: Subcommands that ``--help`` must never mention: machine-facing entry points a human
#: never types. Register them with :func:`_add_hidden_parser`, never by hand.
#:
#: 🔴 ``help=argparse.SUPPRESS`` DOES NOT HIDE A SUBCOMMAND (#2904). argparse honours
#: SUPPRESS for ordinary arguments only; for a subparser choice it stores the sentinel
#: as the choice's help text and renders it verbatim — ``mcp-core  ==SUPPRESS==`` — while
#: still listing the choice in the ``{chat,run,…}`` metavar. The result is the opposite of
#: the intent: an internal sentinel on the first surface a CLI user reads, and the command
#: advertised rather than hidden. Genuinely hiding one takes BOTH halves below.
HIDDEN_COMMANDS = frozenset({"mcp-core", "availability-probe", "optimize-harness"})

#: ``--port`` on every command that talks to this home's running gateway (``home_gateway.reach``).
_HOME_GATEWAY_PORT_HELP = (
    "Port of this home's gateway (default: the port it recorded when it started; "
    "PERSONALCLAW_PORT names one too). A gateway there that is not this home's is refused."
)


def _add_hidden_parser(
    sub: argparse._SubParsersAction, name: str, **kwargs: object
) -> argparse.ArgumentParser:
    """Register ``name`` as a subcommand absent from every rendered help surface.

    Half one of hiding: pass no ``help=`` at all, so argparse builds no
    ``_ChoicesPseudoAction`` and the command gets no row in the command list. (Half two —
    dropping it from the ``{…}`` choices metavar — is :func:`_hide_internal_commands`,
    which must run after the whole tree is built.)

    The ``HIDDEN_COMMANDS`` membership check is the guard rail: a name hidden here but not
    declared there would be silently undocumented rather than deliberately hidden, and
    ``tests/test_cli_help_surface.py`` would not know to hold it to either standard.
    """
    if name not in HIDDEN_COMMANDS:
        raise ValueError(
            f"{name!r} is not declared in HIDDEN_COMMANDS — a subcommand is either "
            f"documented (pass help=) or deliberately hidden (declare it there), never "
            f"neither"
        )
    kwargs.pop("help", None)
    return sub.add_parser(name, **kwargs)  # type: ignore[arg-type]


def _hide_internal_commands(parser: argparse.ArgumentParser) -> None:
    """Drop :data:`HIDDEN_COMMANDS` from every ``{a,b,c}`` metavar in ``parser``'s tree.

    Half two of hiding. argparse derives that metavar from the subparsers action's
    ``choices``, which a hidden command is necessarily still in — it has to stay
    dispatchable. So the metavar is pinned explicitly instead, which is what keeps the
    hidden name out of the usage line and the positional-args line.

    Recomputed over the finished tree, never at registration time: ``mcp-core`` is
    registered mid-list, and pinning the metavar there would freeze it before its later
    siblings existed — silently dropping every command added after it.
    """
    for action in parser._actions:
        if not isinstance(action, argparse._SubParsersAction):
            continue
        if HIDDEN_COMMANDS.intersection(action.choices):
            visible = [c for c in action.choices if c not in HIDDEN_COMMANDS]
            action.metavar = "{%s}" % ",".join(visible)
        # ``choices`` maps every alias to the SAME parser object; dedupe so an aliased
        # subcommand's tree is not walked twice.
        for child in dict.fromkeys(action.choices.values()):
            _hide_internal_commands(child)


#: The command groups whose bare name does something of its own, so it is not a usage error:
#: ``auth``, ``incident`` and ``push`` show their status and ``skills`` lists the installed
#: skills. Every other group needs one of its commands (:func:`_require_subcommands`).
RUN_WITHOUT_A_SUBCOMMAND = frozenset({"auth", "incident", "push", "skills"})


def _require_subcommands(parser: argparse.ArgumentParser) -> None:
    """Make ``personalclaw <group>`` with none of the group's commands a usage error.

    It printed a hand-written usage line, on stdout for twelve groups and with exit 0 for seven,
    so a script read ``personalclaw cron`` as having done something. argparse now refuses it as it
    refuses every other malformed command line: the usage on stderr, ``error: the following
    arguments are required: {list,add,…}``, and exit 2. ``--help`` is unchanged.

    The metavar is pinned to the group's own commands because argparse names a missing
    subcommand by its metavar, and without one by its ``dest`` (``cron_action``). The pinned
    text is what argparse renders by default, so no help surface changes. Runs over the
    finished tree, as :func:`_hide_internal_commands` does, so every command is already there.
    """
    for top in parser._actions:
        if not isinstance(top, argparse._SubParsersAction):
            continue
        for name, group in top.choices.items():
            if name in RUN_WITHOUT_A_SUBCOMMAND:
                continue
            for action in group._actions:
                if isinstance(action, argparse._SubParsersAction):
                    action.required = True
                    if action.metavar is None:
                        action.metavar = "{%s}" % ",".join(action.choices)


def _add_json(
    parser: argparse.ArgumentParser | argparse._MutuallyExclusiveGroup, what: str
) -> None:
    """Give *parser*, or the group of its output forms, ``--json`` (dest ``as_json``): one help
    sentence, written here once, with *what* naming the document it prints."""
    parser.add_argument(
        "--json",
        dest="as_json",
        action="store_true",
        help=f"Print {what} as one JSON document: every key always there, null where it is "
        "not known",
    )


def _add_explain(parser: argparse.ArgumentParser, what: str) -> None:
    """Give *parser* ``--explain``: one help sentence, written here once, with *what* naming the
    guidance it adds on stderr (:func:`personalclaw.cli_output.explain`)."""
    parser.add_argument(
        "--explain",
        action="store_true",
        help=f"Also say on stderr {what}, after the output and never repeating it",
    )


def _add_chat_parser(sub: argparse._SubParsersAction) -> None:
    """``chat``: the attended terminal client of the running gateway's chat (``cli_chat``)."""
    chat_parser = sub.add_parser(
        "chat",
        help="Chat with your assistant through the running gateway",
        epilog="""
Examples:
  personalclaw chat                      # Chat until you type exit (or press Ctrl+D)
  personalclaw chat -m 'check my PRs'    # One message: its reply prints, then it exits
  personalclaw chat --model MODEL        # This chat on another model you set up
  personalclaw chat --cwd . --agent dev  # Work in this folder, as the agent dev
  personalclaw chat --project Website    # A chat in the project Website (its name or id)
  personalclaw chat --session notes      # Go on with the chat named notes (opened the first time)

The chat runs in your running gateway, as a chat you can open in the dashboard. A call
that asks for approval waits for your answer in PersonalClaw (the dashboard or your
phone) or on your paired chat channel. Ctrl+C during a reply stops that turn.
""",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    chat_parser.add_argument("-m", "--message", help="One message: print its reply and exit")
    chat_parser.add_argument(
        "--model", help="Model for this chat (default: Settings → Models & Providers → Models)"
    )
    chat_parser.add_argument("--agent", default="", metavar="NAME", help="Agent to chat with")
    chat_parser.add_argument("--project", default="", help="Project to chat in, by name or id")
    chat_parser.add_argument("--session", default="", metavar="NAME", help="Chat to go on with")
    chat_parser.add_argument("--cwd", default="", metavar="DIR", help="Folder it works in (. here)")
    chat_parser.add_argument(
        "--port",
        type=int,
        default=None,
        help=_HOME_GATEWAY_PORT_HELP,
    )


def _add_auth_parser(sub: argparse._SubParsersAction) -> None:
    """``auth``: the owner login. Setting a password is CLI-only on purpose: a plaintext
    credential should never ride in an HTTP body."""
    auth_parser = sub.add_parser("auth", help="Manage the owner login (password, 2FA)")
    auth_sub = auth_parser.add_subparsers(dest="auth_command")
    auth_setpw = auth_sub.add_parser("set-password", help="Set the owner login password")
    auth_setpw.add_argument("--user", default="", help="Login username (defaults to $USER)")
    auth_sub.add_parser("enable", help="Offer the login form (needs a password first)")
    auth_sub.add_parser("disable", help="Stop offering the login form")
    auth_status = auth_sub.add_parser("status", help="Show whether login and 2FA are configured")
    _add_json(auth_status, "the login and 2FA state")
    auth_totp = auth_sub.add_parser("totp", help="Enroll or disable a 2FA code")
    auth_totp.add_argument("totp_action", choices=("setup", "disable"), nargs="?", default="setup")
    auth_totp.add_argument(
        "--rotate",
        action="store_true",
        help="Replace the enrolled secret (codes from the old authenticator entry stop working)",
    )
    _add_json(auth_totp, "the new secret and its otpauth:// link")
    _add_explain(auth_totp, "what to do with the link and when to require the code")
    auth_enroll = auth_sub.add_parser("enroll", help="Print a single-use code to pair a device")
    auth_enroll.add_argument("--label", default=None, help="A note for your own reference")
    auth_enroll.add_argument(
        "--clear", action="store_true", help="Invalidate every outstanding code"
    )
    _add_explain(auth_enroll, "how long the code works and where it is entered")
    auth_revoke = auth_sub.add_parser("revoke", help="End dashboard sessions")
    auth_revoke.add_argument("--all", action="store_true", help="Revoke every session")
    auth_revoke.add_argument("--port", type=int, default=None, help=_HOME_GATEWAY_PORT_HELP)
    auth_rotate = auth_sub.add_parser(
        "rotate-key", help="Replace the sign-in key, signing every device and token out"
    )
    auth_rotate.add_argument("--port", type=int, default=None, help=_HOME_GATEWAY_PORT_HELP)


def _add_token_parser(sub: argparse._SubParsersAction) -> None:
    """``token``: a sign-in link, the link at ``dashboard.url``, the token alone or one JSON
    document, with ``--explain`` on stderr."""
    token_parser = sub.add_parser(
        "token",
        help="Print a dashboard sign-in link (its token also works as a Bearer header)",
        description=(
            "Print a sign-in link for the dashboard, alone on one line: this computer's, from "
            "this home's gateway. Open it in a browser to sign that browser in, or send the "
            "token after ?token= as an 'Authorization: Bearer' header from a script. Every "
            "sign-in is listed under Settings → Devices & Access → Devices, where it can be "
            "signed out."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""Examples:
  personalclaw token | pbcopy          # copy this computer's sign-in link
  personalclaw token --remote          # the link at dashboard.url, for another device
  TOKEN="$(personalclaw token --bearer --ttl 30m)"
  curl -H "Authorization: Bearer $TOKEN" http://127.0.0.1:<port>/api/status
  personalclaw token --json            # the link, the token and how long it lasts
  personalclaw token --explain         # what the link is and how long it lasts, on stderr

Each run is a new sign-in, and at most 20 that no browser has opened are kept (beyond that the
least recently used is signed out), so a script mints one and reuses it.""",
    )
    token_form = token_parser.add_mutually_exclusive_group()
    token_form.add_argument(
        "--remote",
        action="store_true",
        help="Print the link at dashboard.url's address, for another device (refused while "
        "dashboard.url names none)",
    )
    token_form.add_argument(
        "--bearer",
        action="store_true",
        help="Print the token alone, for an 'Authorization: Bearer' header",
    )
    _add_json(token_form, "the link, the link at dashboard.url, the token and how long it lasts")
    _add_explain(token_parser, "what the link is, how long it lasts and where it is listed")
    token_parser.add_argument(
        "--port",
        type=int,
        default=None,
        help=_HOME_GATEWAY_PORT_HELP,
    )
    token_parser.add_argument(
        "--ttl",
        default="20h",
        help="How long it lasts: 30m, 20h, 7d (default: 20h; at most 90d, the limit for a "
        "long-lived credential — longer is refused)",
    )


def _add_seed_options(parser: argparse.ArgumentParser) -> None:
    """The ``gateway`` options that seed the home before the gateway starts: ``--seed`` and
    ``--seed-replace`` (``seed.seed_cmd``) and ``--seed-local-model`` with the three that
    configure it (``seed_local_model``). One list, for the gateway's parser and for
    :func:`_without_the_seed`, which takes them out of the command line once they have run."""
    parser.add_argument(
        "--seed",
        metavar="FIXTURE",
        help=(
            "Seed $PERSONALCLAW_HOME from the named fixture BEFORE starting the "
            "gateway (dev tool). Fixture must exist under "
            "personalclaw/tests_fixtures/. The gateway then runs normally "
            "against the populated $PERSONALCLAW_HOME. Refuses when "
            "$PERSONALCLAW_HOME is the main gateway home (~/.personalclaw) or "
            "when the target is non-empty (use --seed-replace to wipe + re-seed)."
        ),
    )
    parser.add_argument(
        "--seed-replace",
        action="store_true",
        help=(
            "When used with --seed, empty $PERSONALCLAW_HOME before copying the "
            "fixture (the lock its gateway holds stays). Ignored without --seed. "
            "Does NOT override the main-gateway-home rail — ~/.personalclaw is "
            "refused regardless — and a home another gateway serves is refused "
            "before anything in it is touched."
        ),
    )
    parser.add_argument(
        "--seed-local-model",
        action="store_true",
        help=(
            "Bind a local Ollama provider into $PERSONALCLAW_HOME so the home can "
            "actually run a chat turn — which is what makes approvals and artifacts "
            "reachable. Conditional and non-fatal: when no local Ollama answers, "
            "nothing is written and the gateway starts against the plain fixture. "
            "Endpoint and model default to http://localhost:11434 and the endpoint's "
            "most recently modified chat model; override with "
            "--local-model-endpoint / --local-model or the matching "
            "$PERSONALCLAW_LOCAL_MODEL_ENDPOINT / $PERSONALCLAW_LOCAL_MODEL env vars."
        ),
    )
    parser.add_argument(
        "--local-model-endpoint",
        metavar="URL",
        help="Ollama endpoint for --seed-local-model (default http://localhost:11434)",
    )
    parser.add_argument(
        "--local-model",
        metavar="MODEL_ID",
        help=(
            "Model id to bind for --seed-local-model (default: the endpoint's most "
            "recently modified chat-capable model)"
        ),
    )
    parser.add_argument(
        "--local-model-apps-dir",
        metavar="DIR",
        help=(
            "Local checkout of the apps repo to install the ollama-models provider app "
            "from, when --seed-local-model finds it not already installed in the home"
        ),
    )


def _without_the_seed(argv: list[str]) -> list[str]:
    """*argv*, a ``gateway`` command line, without the options that seed the home
    (:func:`_add_seed_options`), read the way the gateway's own parser reads them: a value given
    after ``=`` or as the next word, and an option shortened to a prefix. Every other word stays,
    in its order."""
    try:
        at = argv.index("gateway", 1)
    except ValueError:
        return list(argv)
    seeding = argparse.ArgumentParser(add_help=False)
    _add_seed_options(seeding)
    _seeded, rest = seeding.parse_known_args(argv[at + 1 :])
    return [*argv[: at + 1], *rest]


def build_parser() -> argparse.ArgumentParser:
    """Build the whole ``personalclaw`` argument parser.

    Separate from :func:`main` so the rendered help surface is testable in-process:
    ``main`` reads ``.env`` files and touches ``PERSONALCLAW_HOME`` before parsing, so a
    test that had to go through it could not walk the parser tree without side effects.
    """
    parser = argparse.ArgumentParser(
        prog="personalclaw",
        description="PersonalClaw — personal AI agent",
    )
    parser.add_argument("--version", action="version", version=f"personalclaw {__version__}")
    parser.add_argument(
        "--verbose",
        "-v",
        action="count",
        default=0,
        help="Increase log verbosity (-v INFO, -vv DEBUG)",
    )

    sub = parser.add_subparsers(dest="command")

    # Helper for commands with examples
    _fmt = argparse.RawDescriptionHelpFormatter

    _add_chat_parser(sub)

    # run — headless one-shot scripted turn.
    # NOTE: `run` is a NEW TOP-LEVEL command. The pre-existing `run` in this parser is
    # `spawn run` (a nested subagent verb, line ~466) — a different namespace, so there
    # is no collision. `run` and `chat` are two clients of the gateway's chat: `chat` is
    # attended (a call that asks waits for your answer), `run` is headless (read-only
    # unless --allow, since nobody is there to ask), so they stay two commands rather
    # than two behaviours behind one flag.
    run_parser = sub.add_parser(
        "run",
        help="Run one headless turn against the local gateway (scripting/CI)",
        epilog="""
Examples:
  personalclaw run -p 'summarise my open PRs'
  personalclaw run -p 'what changed today?' --format json | jq -r .result
  personalclaw run -p 'audit this repo' --cwd . --format streaming-json
  personalclaw run -p 'fix the typo in README' --allow      # writes need the grant

Read-only by default: every non-read-only tool is denied unless --allow is passed.
The posture is announced on stderr, so stdout stays pipeable.
""",
        formatter_class=_fmt,
    )
    run_parser.add_argument(
        "-p",
        "--prompt",
        required=True,
        help="The prompt for this one turn (required; must be non-empty)",
    )
    run_parser.add_argument(
        "--format",
        choices=["plain", "json", "streaming-json"],
        default="plain",
        help="plain = final text; json = one result document; streaming-json = NDJSON of the WS frames",  # noqa: E501
    )
    run_parser.add_argument("--agent", default="", help="Agent to run the turn as")
    run_parser.add_argument("--model", default="", help="Model override for this turn")
    run_parser.add_argument(
        "--session",
        default="",
        help="Named persistent session to continue (default: a fresh stateless one-shot)",
    )
    run_parser.add_argument("--cwd", default="", help="Working directory for the turn's tools")
    run_parser.add_argument(
        "--allow",
        action="store_true",
        help="Grant write/execute tools for this run and approve its calls without asking (default is read-only; the grant is printed to stderr)",  # noqa: E501
    )
    run_parser.add_argument(
        "--timeout",
        type=float,
        default=0.0,
        help="Ceiling on the turn in seconds (default 600); past it, run stops the turn in the gateway",  # noqa: E501
    )
    run_parser.add_argument(
        "--port",
        type=int,
        default=None,
        help=_HOME_GATEWAY_PORT_HELP,
    )

    # doctor
    doctor_parser = sub.add_parser("doctor", help="Verify PersonalClaw setup")
    doctor_parser.add_argument(
        "--paths",
        action="store_true",
        help="Print resolved install paths (reference docs, config, skills, install dir) and exit",  # noqa: E501
    )
    doctor_parser.add_argument(
        "--crypto",
        action="store_true",
        help=(
            "Check the cryptography library this install carries (a Fernet round trip and an "
            "X.509 parse), print its version and its OpenSSL's, and exit"
        ),
    )
    doctor_parser.add_argument(
        "--rebuild-routing-stats",
        action="store_true",
        help="Refold routing_stats.json from the model-call audit log and exit",
    )
    doctor_parser.add_argument(
        "--start-agent-clis",
        action="store_true",
        help=(
            "Also START each agent CLI an installed agent app set up, once — its ACP handshake "
            "and one empty session, as its Test in Settings → Models & Providers → Providers does "
            "— to check it runs and is signed in. Without this, doctor only checks each is "
            "installed and shows its last Test"
        ),
    )

    # gateway
    gw_parser = sub.add_parser(
        "gateway", help="Start the PersonalClaw server (dashboard + channels)"
    )
    gw_parser.add_argument(
        "--headless",
        dest="headless",
        action="store_true",
        help=(
            "Headless mode — run without the dashboard: none of its pages are served and no "
            "dashboard address, sign-in link or SSH tunnel instructions are printed. Channels, "
            "automations and the API the CLI and the agent's tools use run as they do with it"
        ),
    )
    gw_parser.add_argument(
        "--no-crons",
        action="store_true",
        help="Skip cron scheduler — use when another instance handles cron execution",
    )
    _add_seed_options(gw_parser)
    gw_parser.add_argument(
        "--no-open",
        action="store_true",
        help="Do not auto-open the dashboard URL in the default browser on startup",
    )
    gw_parser.add_argument(
        "--safe-surfaces",
        action="store_true",
        help=(
            "Serve the dashboard in SAFE-SURFACES mode: only the shipped core (L0) "
            "surfaces resolve — no app-contributed pages or components, no user/agent "
            "surface overlays, tiles rendered inert. The recovery route when a "
            "contributed or generated surface breaks the app. Equivalent to opening "
            "#/dashboard?safe=1, but process-wide and unaffected by the URL."
        ),
    )
    gw_parser.add_argument(
        "--port",
        metavar="PORT",
        help=(
            "Override the dashboard port. Pass an integer (e.g. --port 9999) "
            "for a fixed port, or --port auto to bind to an ephemeral port "
            "(OS-assigned). When omitted, falls back to the value in config "
            "(dashboard.url)."
        ),
    )
    gw_parser.add_argument(
        "--json-ready",
        action="store_true",
        help=(
            "Print a single line `PERSONALCLAW_READY:{...}` to stdout once the "
            "dashboard is bound. Payload includes port, token, token_expires_in, "
            "token_expires_at, pid, PERSONALCLAW_HOME and window_door. Used by test harnesses to "
            "discover the bound ephemeral port and authenticate without polling. NOTE: "
            "the token is an owner sign-in that lasts as long as a browser sign-in "
            "(auth.session_ttl, 30 days by default) — treat the READY line as sensitive "
            "and do not commit captured stdout to shared logs."
        ),
    )
    gw_parser.add_argument(
        "--approval",
        choices=["reads", "yolo", "interactive"],
        help=(
            "How the agents PersonalClaw runs in the background (a subagent, and the "
            "agent an automation or a workflow step starts) have their tool calls "
            "approved. 'reads' approves a tool that declares it only reads and a "
            "read-only shell command, and asks for the rest; 'yolo' approves every "
            "call (refused unless PERSONALCLAW_HOME is explicitly set to a "
            "non-default location); 'interactive' asks on your channel or the "
            "dashboard, as omitting it does. A chat keeps its own approval mode."
        ),
    )
    gw_parser.add_argument(
        "--test-mode",
        action="store_true",
        help=(
            "Convenience alias for --port auto --no-open --json-ready "
            "--approval reads. An explicit --port or --approval value "
            "overrides the bundle's default (e.g. --test-mode --approval "
            "yolo uses yolo). The boolean flags --no-open and --json-ready "
            "are forced on by --test-mode and cannot be opted out of."
        ),
    )

    # setup
    setup_parser = sub.add_parser("setup", help="Install agent config and configure credentials")
    setup_parser.add_argument(
        "--agent-only",
        action="store_true",
        help="Only install agent config, skip credential prompts",
    )
    setup_parser.add_argument(
        "--clean",
        action="store_true",
        help="Fresh install — don't merge MCP servers/tools from existing config",
    )
    setup_parser.add_argument(
        "--mode",
        choices=["docker", "service", "none"],
        default="",
        help="Deployment mode: docker (one container), service (systemd/launchd), or none",
    )
    setup_parser.add_argument(
        "--provider",
        default="",
        metavar="RUNTIME",
        help=(
            "Runtime for an agent that names none: native (the built-in loop, on the models bound "
            "in Settings → Models & Providers → Models), acp, or acp:<cli> for an agent CLI"
        ),
    )
    setup_parser.add_argument(
        "--credential",
        default="",
        metavar="NAME[=VALUE]",
        help=(
            "Save a secret under NAME in the credential store Settings → Secrets lists, for "
            "{{secret:NAME}} and a provider's credential to read (the value after =, else "
            "from the environment variable NAME)"
        ),
    )
    setup_parser.add_argument(
        "--app",
        default="",
        metavar="NAME",
        help="Run only the named installed app's cli.setup step (skip core + other apps)",
    )

    # cron
    cron_parser = sub.add_parser(
        "cron",
        help="Manage scheduled jobs",
        epilog="""
Examples:
  personalclaw cron list
  personalclaw cron add 'daily-status' 'show status' --every 86400 --yes
  personalclaw cron add 'weekday-9am' 'check issues' --cron '0 9 * * MON-FRI' --yes
  personalclaw cron update <job-id> --approval-mode auto --yes
  personalclaw cron remove <job-id>

A job runs an agent with its tools when you are not there, so adding one, changing what it
runs and --approval-mode auto each need your yes: without --yes the command says what it would
allow and changes nothing.
""",
        formatter_class=_fmt,
    )
    cron_sub = cron_parser.add_subparsers(dest="cron_action")
    cron_list = cron_sub.add_parser("list", help="List cron jobs")
    _add_json(cron_list, "every automation, its id, schedule and message")
    cron_add = cron_sub.add_parser("add", help="Add a cron job")
    _add_json(cron_add, "the automation it made, the row cron list --json lists for it,")
    cron_add.add_argument("name", help="Job name")
    cron_add.add_argument("message", help="Message to send to agent")
    # One cadence, and only one: a missing or doubled one is the parser's usage error (exit 2).
    cron_cadence = cron_add.add_mutually_exclusive_group(required=True)
    cron_cadence.add_argument("--every", type=int, help="Interval in seconds")
    cron_cadence.add_argument(
        "--cron", dest="cron_expr", help='Cron expression (e.g. "0 9 * * MON-FRI")'
    )
    cron_add.add_argument(
        "--channel",
        help="Where results go: a chat channel's name (your DMs there) or <name>:<chat id>",
    )
    cron_add.add_argument(
        "--approval-mode",
        dest="approval_mode",
        choices=["auto"],
        default="",
        help='Tool approval mode ("auto" to auto-approve all tools)',
    )
    cron_add.add_argument(
        "--yes",
        action="store_true",
        help="Allow what the job needs your yes for (the command says what) without asking",
    )
    cron_update = cron_sub.add_parser("update", help="Update a cron job")
    cron_update.add_argument("job_id", help="Job ID to update")
    cron_update.add_argument("--name", help="New job name")
    cron_update.add_argument("--message", help="New message")
    cron_new_cadence = cron_update.add_mutually_exclusive_group()
    cron_new_cadence.add_argument(
        "--every", type=int, dest="every_secs", help="New interval in seconds"
    )
    cron_new_cadence.add_argument("--cron", dest="cron_expr", help="New cron expression")
    cron_update.add_argument(
        "--channel", help="New place results go: a chat channel's name or <name>:<chat id>"
    )
    cron_update.add_argument(
        "--approval-mode",
        dest="approval_mode",
        choices=["auto", "default"],
        default=None,
        help='Tool approval mode ("auto" to auto-approve, "default" to reset)',
    )
    cron_update.add_argument(
        "--yes",
        action="store_true",
        help="Allow what the change needs your yes for (the command says what) without asking",
    )
    cron_rm = cron_sub.add_parser("remove", help="Remove a cron job")
    cron_rm.add_argument("job_id", help="Job ID to remove")
    cron_pause = cron_sub.add_parser("pause", help="Pause a cron job")
    cron_pause.add_argument("job_id", help="Job ID to pause")
    cron_resume = cron_sub.add_parser("resume", help="Resume a cron job")
    cron_resume.add_argument("job_id", help="Job ID to resume")
    cron_trigger = cron_sub.add_parser("trigger", help="Fire a cron job immediately")
    cron_trigger.add_argument("job_id", help="Job ID to trigger now")

    # automation. `cron` stays as-is for one release — the migration makes the
    # legacy file read-only rather than gone, and `verify-migration` is the command that check
    # depends on.
    automation_parser = sub.add_parser(
        "automation",
        help="Manage the unified trigger substrate",
        epilog="""
Examples:
  personalclaw automation verify-migration      # diff crons.json against triggers.json
  personalclaw automation verify-migration --json
""",
        formatter_class=_fmt,
    )
    automation_sub = automation_parser.add_subparsers(dest="automation_action")
    automation_verify = automation_sub.add_parser(
        "verify-migration",
        help="Diff crons.json against triggers.json row for row (read-only)",
    )
    automation_verify.add_argument(
        "--json", action="store_true", dest="as_json", help="Emit the report as JSON"
    )

    # spawn
    spawn_parser = sub.add_parser(
        "spawn",
        help="Manage background subagents",
        epilog="""
Examples:
  personalclaw spawn run 'check my open PRs'        # Wait for result
  personalclaw spawn run --async 'analyze logs'     # Fire-and-forget
  personalclaw spawn list                           # Show active subagents
""",
        formatter_class=_fmt,
    )
    spawn_sub = spawn_parser.add_subparsers(dest="spawn_action")
    subagent_run = spawn_sub.add_parser("run", help="Spawn a subagent")
    subagent_run.add_argument("task", help="Task for the subagent")
    subagent_run.add_argument(
        "--async",
        dest="fire_and_forget",
        action="store_true",
        help="Fire-and-forget (don't wait for result)",
    )
    spawn_list = spawn_sub.add_parser("list", help="List subagents")
    _add_json(spawn_list, "every subagent the gateway knows")
    spawn_parser.add_argument("--port", type=int, default=None, help=_HOME_GATEWAY_PORT_HELP)

    # snapshot / restore
    snap_parser = sub.add_parser("snapshot", help="Create a portable backup of PersonalClaw state")
    snap_parser.add_argument("output_dir", nargs="?", default=None)
    snap_parser.add_argument("--keep", type=int, default=7, help="Keep N most recent snapshots")
    snap_parser.add_argument(
        "--list",
        action="store_true",
        dest="list_snapshots",
        help="List existing snapshots, one path per line, newest first",
    )
    _add_json(snap_parser, "the snapshot a run creates, its path and size,")

    # project — move ONE project between machines as a manifest ZIP. Distinct from `snapshot`, which
    # is whole-home: a user who wants to hand a colleague one project has no business shipping their
    # memory database, and the archive's secret-exclusion + per-entity digests are what make the
    # narrower artifact safe to send.
    project_parser = sub.add_parser("project", help="Export or import a single project archive")
    project_sub = project_parser.add_subparsers(dest="project_command")
    proj_export = project_sub.add_parser("export", help="Write one project to a manifest ZIP")
    proj_export.add_argument("project", help="Project id or name")
    proj_export.add_argument("-o", "--output", help="Archive path (default: ./<name>.zip)")
    proj_export.add_argument(
        "--passphrase",
        default="",
        help="Encrypt the archive (AES-GCM). Lose this and the archive is unreadable.",
    )
    proj_import = project_sub.add_parser("import", help="Import a project archive")
    proj_import.add_argument("archive", help="Path to a project .zip")
    proj_import.add_argument(
        "--dry-run", action="store_true", help="Plan the import without writing anything"
    )
    proj_import.add_argument("--passphrase", default="", help="Passphrase for an encrypted archive")

    workflow_parser = sub.add_parser("workflow", help="Inspect and replay workflow runs")
    workflow_sub = workflow_parser.add_subparsers(dest="workflow_command")
    wf_replay = workflow_sub.add_parser(
        "replay",
        help="Re-drive a completed run's decision path and report the first divergent node",
    )
    wf_replay.add_argument("run_id", help="The run id to replay")
    _add_json(wf_replay, "the trajectory diff")

    rest_parser = sub.add_parser(
        "restore", help="Restore PersonalClaw state from a snapshot or an export archive"
    )
    rest_parser.add_argument(
        "snapshot",
        nargs="?",
        help="Snapshot .tar.gz, or export .zip from Settings → Backups & Data → Import / Export",
    )
    rest_parser.add_argument("--mode", choices=("replace", "merge"))
    rest_parser.add_argument("--dry-run", action="store_true")
    rest_parser.add_argument("--components", help="Comma-separated components to restore")
    rest_parser.add_argument("--list-components", action="store_true")
    rest_parser.add_argument(
        "--force", action="store_true", help="Replace even while the gateway is running"
    )

    # inbound — the shared inbound access seam
    inbound_parser = sub.add_parser(
        "inbound",
        help=(
            "Manage the inbound access surfaces (openai, mcp, a2a, capture, bridge) and the "
            "webhook's sender tokens"
        ),
    )
    inbound_sub = inbound_parser.add_subparsers(dest="inbound_command")
    inbound_token = inbound_sub.add_parser(
        "token", help="Create, inspect or revoke a surface token"
    )
    inbound_token.add_argument(
        "token_action", choices=("create", "show", "revoke"), nargs="?", default="create"
    )
    # `choices` is deliberately NOT set from `EXTERNAL_ACCESS_SURFACES` here: importing
    # the config loader at parser-build time would put a heavy module on every CLI
    # invocation's import path. `inbound_cmd` validates against the single declaration
    # and names the known set on a miss, so a typo still gets the full list.
    inbound_token.add_argument(
        "surface",
        nargs="?",
        default="mcp",
        help="Surface name: openai, mcp, a2a, capture or bridge (default: mcp)",
    )
    inbound_token.add_argument(
        "--rotate",
        action="store_true",
        help="Replace an existing token (the old one stops working)",
    )
    inbound_token.add_argument(
        "--ttl",
        default=None,
        help=(
            "How long a created token works: 30m, 20h, 7d (default: 90d, the limit for a "
            "long-lived credential — longer is refused)"
        ),
    )
    _add_json(inbound_token, "the created token, where it is stored and how long it lasts")
    _add_explain(
        inbound_token, "where the created token is stored, how long it lasts and how " "it is sent"
    )
    inbound_webhook = inbound_sub.add_parser(
        "webhook", help="Make, list or revoke the sender tokens that fire a webhook automation"
    )
    webhook_sub = inbound_webhook.add_subparsers(dest="webhook_action", required=True)
    webhook_create = webhook_sub.add_parser(
        "create", help="Make a sender token for a webhook automation, shown once"
    )
    webhook_create.add_argument(
        "automation", help="The automation's id, as `personalclaw cron list` shows it"
    )
    webhook_create.add_argument(
        "--label", default="", help="What to call the program it is for (default: from its name)"
    )
    webhook_create.add_argument(
        "--ttl",
        default="90d",
        help="How long it works: 30m, 20h, 7d (default: 90d, the limit — longer is refused)",
    )
    _add_json(webhook_create, "the sender token, the address it fires and a curl command")
    _add_explain(
        webhook_create, "how long the sender token works, where it posts and how to try it"
    )
    webhook_list = webhook_sub.add_parser("list", help="List the sender tokens made here")
    webhook_list.add_argument("automation", nargs="?", default="", help="Only this automation's")
    webhook_revoke = webhook_sub.add_parser("revoke", help="Revoke a sender token")
    webhook_revoke.add_argument("client_id", help="Its id, as `list` shows it")

    # capture — telemetry import for agents that cannot be proxied.
    # The proxy half of capture needs no CLI; this half does,
    # because the input is a file a human exported from another tool.
    capture_parser = sub.add_parser(
        "capture", help="Import exported agent logs into the capture store"
    )
    capture_sub = capture_parser.add_subparsers(dest="capture_action")
    capture_import = capture_sub.add_parser(
        "import", help="Normalise an exported agent log and stage it"
    )
    capture_import.add_argument("file", help="Path to the exported log")
    capture_import.add_argument(
        "--format",
        default="jsonl",
        choices=("jsonl", "json", "sse"),
        help="jsonl (Claude Code session), json (OpenAI request log), sse (raw event dump)",
    )
    capture_import.add_argument(
        "--source",
        default="import",
        help="Label recorded on every staged record (e.g. the agent's name)",
    )
    capture_import.add_argument(
        "--json", dest="as_json", action="store_true", help="Emit the report as JSON"
    )

    _add_auth_parser(sub)

    # push — the phone's content-free wake-up transport
    push_parser = sub.add_parser("push", help="Set up content-free push to your phone")
    push_sub = push_parser.add_subparsers(dest="push_command")
    push_init_p = push_sub.add_parser("init", help="Generate the VAPID keypair (web push)")
    push_init_p.add_argument(
        "--force",
        action="store_true",
        help="Rotate an existing keypair — INVALIDATES every subscribed device",
    )
    push_sub.add_parser("status", help="Show the backend, keypair and subscribed devices")
    push_test = push_sub.add_parser("test", help="Send one content-free ping to every device")
    push_test.add_argument("--kind", default="approval", help="Payload kind (default: approval)")
    push_test.add_argument("--item-id", default="test", help="Payload item id (default: test)")

    # backup — deterministic shard export + verification. A copy of the records
    # to review and diff; the backup a restore reads is `personalclaw snapshot`.
    backup_parser = sub.add_parser(
        "backup",
        help=(
            "Export your records as deterministic shards to review and diff, and verify an "
            "export (the backup a restore reads is `personalclaw snapshot`)"
        ),
    )
    backup_sub = backup_parser.add_subparsers(dest="backup_command")
    backup_export = backup_sub.add_parser(
        "export",
        help=(
            "Export your records to canonical JSONL shards + a SHA manifest: no folder of "
            "files, and not a backup (see `personalclaw snapshot`)"
        ),
    )
    backup_export.add_argument(
        "out_dir",
        nargs="?",
        default=None,
        help=(
            "Shard directory (default: <home>/shards): empty, or holding an earlier export, "
            "of which only what the export wrote is replaced"
        ),
    )
    backup_export.add_argument(
        "--incremental",
        action="store_true",
        help="Export only entries whose content changed since the last export",
    )
    backup_validate = backup_sub.add_parser(
        "validate", help="Verify an export: manifest, sizes, row counts, sha256, parseability"
    )
    backup_validate.add_argument(
        "shard_dir", nargs="?", default=None, help="Shard directory (default: <home>/shards)"
    )

    # footprint (disk usage + reclaim)
    footprint_parser = sub.add_parser(
        "footprint",
        help="Per-store bytes on disk, how fast they are growing, and how to get them back",
        epilog="""
Examples:
  personalclaw footprint            # per-store bytes + the growth rate
  personalclaw footprint --json     # the same data, for a script
  personalclaw footprint --reclaim  # compact every database and report the bytes freed

Every run records one sample, so a rate appears from the SECOND run onward — a single
reading cannot tell "not growing" from "measured once". The scheduled maintenance tick
records samples and reclaims daily on its own; --reclaim is for wanting the space now.
""",
        formatter_class=_fmt,
    )
    _add_json(footprint_parser, "the report (with what --reclaim did, null when nothing ran)")
    footprint_parser.add_argument(
        "--reclaim",
        action="store_true",
        help="Compact every store (FTS5 merge + VACUUM) and report the bytes actually freed",
    )

    # security
    sec_parser = sub.add_parser("security", help="Security audit and deny list")

    # eval (benchmark harness)
    eval_parser = sub.add_parser(
        "eval",
        help="Run multi-session evaluation scenarios",
        epilog="""
Examples:
  personalclaw eval                         # smoke test (~30s)
  personalclaw eval memory_recall_basic     # specific scenario
  personalclaw eval --all                   # all scenarios (slow)
""",
        formatter_class=_fmt,
    )
    eval_parser.add_argument(
        "scenarios",
        nargs="*",
        default=[],
        help="Scenario names to run (without extension). Default: smoke_test",
    )
    eval_parser.add_argument(
        "--all", action="store_true", dest="all_scenarios", help="Run all scenarios"
    )
    eval_parser.add_argument("--judge", action="store_true", help="Enable LLM judge scoring")

    # judge-bench
    bench_parser = sub.add_parser(
        "judge-bench",
        help="Benchmark the judge across tiers and sample counts; print the tier table",
        epilog="""
Examples:
  personalclaw judge-bench --dry-run          # the spend preflight, nothing called
  personalclaw judge-bench                    # the full matrix (540 judge calls)
  personalclaw judge-bench --tiers fast,reasoning --samples 1,3
  personalclaw judge-bench --list-sets

The table says which tier each rubric class actually needs; rebinding is a user
action on Settings -> Models, never automatic.
""",
        formatter_class=_fmt,
    )
    bench_parser.add_argument(
        "fixture_set",
        nargs="?",
        default="starter",
        help="Fixture set name or path (default: starter)",
    )
    bench_parser.add_argument(
        "--tiers", default="", help="Comma-separated judge tiers (default: fast,standard,reasoning)"
    )
    bench_parser.add_argument(
        "--samples", default="", help="Comma-separated judge_samples counts (default: 1,3,5)"
    )
    bench_parser.add_argument(
        "--budget", type=float, default=0.0, help="Hard spend cap in USD (0 = no cap)"
    )
    bench_parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print the cell/judge-call preflight and exit without calling a model",
    )
    bench_parser.add_argument(
        "--list-sets", action="store_true", help="List runnable fixture sets and exit"
    )

    # eval-harvest (the harvested regression suite: real runs -> scenario library cases)
    harvest_parser = sub.add_parser(
        "eval-harvest",
        help="Harvest real workflow runs from the Run Ledger into scenario-library cases",
        epilog="""
Examples:
  personalclaw eval-harvest --dry-run          # what WOULD be harvested, nothing written
  personalclaw eval-harvest                    # harvest the 50 most recent terminal runs
  personalclaw eval-harvest --workflow daily_digest --limit 200
  personalclaw eval-harvest --list             # the harvested suite already installed

Harvested cases land beside the shipped scenarios in ~/.personalclaw/evals/scenarios/
as harvested_*.json, so `personalclaw eval --all` runs them. Inputs are read from the
ledger's redacted run_started record, never from the run row. An empty population is
reported as a refusal (exit 1), which is not the same as a suite of zero cases.
""",
        formatter_class=_fmt,
    )
    harvest_parser.add_argument(
        "--workflow", default="", help="Only harvest runs of this workflow definition"
    )
    harvest_parser.add_argument(
        "--limit", type=int, default=0, help="How many recent runs to consider (default: 50)"
    )
    harvest_parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Build and hash the cases but write nothing",
    )
    harvest_parser.add_argument(
        "--list", action="store_true", dest="list_suite", help="List the installed harvested suite"
    )

    # study
    study_parser = sub.add_parser(
        "study",
        help="Run a pre-registered template A/B study over the harvested suite",
        epilog="""
Examples:
  personalclaw study --list                    # every registered study and its verdict
  personalclaw study --view <study_id>         # one study's registration + verdict
  personalclaw study --run <study_id> --dry-run  # the spend preflight, nothing called
  personalclaw study --run <study_id>          # the real k-run paired A/B

A study is pre-registered when the flywheel FILES a template diff (registration is
free and must precede arm 1); running it spends real money, so it is always a
deliberate invocation and --dry-run prints the arm + judge call counts first. The
locked/ checks never leave the machine that registered the study.
""",
        formatter_class=_fmt,
    )
    study_parser.add_argument("--list", action="store_true", help="List every registered study")
    study_parser.add_argument("--view", default="", help="Print one study's registration + verdict")
    study_parser.add_argument("--run", default="", help="Run this registered study id")
    study_parser.add_argument(
        "--dry-run", action="store_true", help="Print the spend preflight and call nothing"
    )
    study_parser.add_argument(
        "--samples", type=int, default=0, help="Judge samples per position (default: 3)"
    )

    sec_sub = sec_parser.add_subparsers(dest="sec_action")
    sec_sub.add_parser(
        "audit", help="Scan conversation history and memory for suspicious tool usage and content"
    )
    sec_sub.add_parser("deny-list", help="Show active deny patterns")
    sel_parser = sec_sub.add_parser("events", help="Show recent security event log entries")
    sel_parser.add_argument("-n", "--limit", type=int, default=20, help="Number of entries")
    sec_sub.add_parser("verify", help="Verify security event log HMAC integrity")

    # ablation
    abl_parser = sub.add_parser(
        "ablation",
        help="Measure whether a harness component still earns its keep (keep/remove/lighten)",
        epilog="""
Examples:
  personalclaw ablation --list                       # the registry (ships empty)
  personalclaw ablation --dry-run                    # the cell preflight, nothing called
  personalclaw ablation --force                      # measure the next component now
  personalclaw ablation --component judge-node
  personalclaw ablation --skill code/release-flow     # the skill bench, over its consulted runs

The component is toggled by an overlay applied ONLY inside the spawned child; your live
spec and config are never edited, and a run that leaked an edit refuses to report. A
no-delta verdict files a retirement proposal — removing anything stays your call.
""",
        formatter_class=_fmt,
    )
    abl_parser.add_argument(
        "--list", action="store_true", dest="list_components", help="List registered components"
    )
    abl_parser.add_argument(
        "--component", default="", help="Measure this component id instead of the next in rotation"
    )
    abl_parser.add_argument(
        "--skill", default="", help="Bench one SKILL surfaced-vs-suppressed instead"
    )
    abl_parser.add_argument(
        "--subject",
        default="",
        help=(
            "Override the scenario --skill replays. Default: the newest harvested case whose "
            "run consulted the skill (`personalclaw eval-harvest` builds them)"
        ),
    )
    abl_parser.add_argument("--trials", type=int, default=3, help="Trials per arm (default: 3)")
    abl_parser.add_argument(
        "--budget", type=float, default=0.0, help="Hard spend cap in USD (0 = no cap)"
    )
    abl_parser.add_argument(
        "--force", action="store_true", help="Measure even if the cadence is not due"
    )
    abl_parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print the cell preflight and exit without calling a model",
    )

    # eval-gate (the Loop-2 cheap gate)
    gate_parser = sub.add_parser(
        "eval-gate",
        help="Re-run the cheap gate subset before/after a proposal's change",
        epilog="""
Examples:
  personalclaw eval-gate --list                  # the gate subset and its turn cost
  personalclaw eval-gate skill-1a2b3c --dry-run  # the cell preflight, nothing called
  personalclaw eval-gate skill-1a2b3c            # measure, and attach {before, after, pin}

The scores land ON the proposal, so its card shows the before/after columns before you
accept. A proposal with no gate run reads "ungated" and stays acceptable — the gate is
evidence, never a lock.
""",
        formatter_class=_fmt,
    )
    gate_parser.add_argument(
        "proposal", nargs="?", default="", help="The learning-proposal id to gate"
    )
    gate_parser.add_argument(
        "--list",
        action="store_true",
        dest="list_subset",
        help="List the gate subset (and every tagged scenario excluded from it, with the reason)",
    )
    gate_parser.add_argument(
        "--budget",
        type=float,
        default=0.0,
        help="Hard spend cap in USD for this run (0 = use evals.default_budget_usd)",
    )
    gate_parser.add_argument(
        "--trials", type=int, default=1, help="Trials per scenario per arm (default: 1)"
    )
    gate_parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print the cell preflight and exit without calling a model",
    )

    # retrieval-eval
    ret_parser = sub.add_parser(
        "retrieval-eval",
        help="Per-arm P@5/R@5 ablation over your knowledge and memory retrieval",
        epilog="""
Examples:
  personalclaw retrieval-eval                     # mine + score BOTH stores, separately
  personalclaw retrieval-eval --store knowledge   # one store only
  personalclaw retrieval-eval --mine              # (re)mine the qrels and stop
  personalclaw retrieval-eval --card              # the hand-labeling card, as JSON
  personalclaw retrieval-eval --card > card.json  # ...then edit "relevant" per query
  personalclaw retrieval-eval --label card.json   # fold the hand labels back in

--card prints one JSON document: a store's card, or both stores' cards as a list, which --label
reads back.

Both stores are read-only here: a run that wrote to knowledge.db or memory.db refuses to
report. Every mask's P@5/R@5 lands under ~/.personalclaw/evals/matrices/<run>/, and the
per-arm marginal contribution is the leave-one-out delta with an enable/hold verdict.
""",
        formatter_class=_fmt,
    )
    ret_parser.add_argument(
        "--store",
        default="both",
        choices=["both", "knowledge", "memory"],
        help="Which store to measure (default: both, run separately)",
    )
    ret_parser.add_argument(
        "-k", type=int, default=5, dest="k", help="Cutoff for P@k/R@k (default: 5)"
    )
    ret_parser.add_argument(
        "--mine",
        action="store_true",
        help="Mine the qrels from your events, save the benchmark, and stop",
    )
    ret_parser.add_argument(
        "--card", action="store_true", help="Print the hand-labeling card as JSON and stop"
    )
    ret_parser.add_argument(
        "--label", default="", help="Apply a completed hand-label card (a JSON file)"
    )

    update_parser = sub.add_parser("update", help="Update PersonalClaw to the latest version")
    # `--to` is the rollback (and the "stay on this release") entry point. It PINS
    # `updates.pin` before applying, so the pin survives the install and the next
    # scheduled check/apply stays on that release instead of jumping forward again.
    update_parser.add_argument(
        "--to",
        default="",
        metavar="VERSION",
        help=(
            "Install an exact release (e.g. 0.1.3) instead of the channel's newest — "
            "pins updates.pin, so it also rolls BACK. Snapshot first: personalclaw snapshot"
        ),
    )

    # stop
    stop_parser = sub.add_parser("stop", help="Stop this home's PersonalClaw gateway")
    stop_parser.add_argument(
        "--port",
        type=int,
        default=None,
        help="Stop it only if it listens on this port (default: wherever it listens)",
    )

    # restart
    restart_parser = sub.add_parser(
        "restart",
        help="Restart the PersonalClaw gateway (service if installed, else foreground)",
    )
    restart_parser.add_argument(
        "--port",
        type=int,
        default=None,
        help="Restart it only if it listens on this port; with none running, start one on it "
        "(default: the port it had, else PERSONALCLAW_PORT or dashboard.url)",
    )

    # consolidate — run skill/memory extraction over a session's transcript on
    # demand (the same path the idle poll and session-end triggers use).
    consolidate_parser = sub.add_parser(
        "consolidate",
        help="Extract skills/memory from a session transcript now",
    )
    consolidate_group = consolidate_parser.add_mutually_exclusive_group(required=True)
    consolidate_group.add_argument(
        "key", nargs="?", default=None, help="Session key to consolidate"
    )
    consolidate_group.add_argument(
        "--all", action="store_true", help="Consolidate every known session"
    )

    # service — install/uninstall/status as a system-level systemd unit (Linux,
    # /etc/systemd/system/, requires sudo) or launchd LaunchAgent (macOS,
    # ~/Library/LaunchAgents/, no sudo) so the gateway survives SSH disconnect,
    # auto-restarts on crash, and auto-starts on boot.
    svc_parser = sub.add_parser(
        "service",
        help="Manage the PersonalClaw gateway as a system service (requires sudo on Linux)",
    )
    svc_sub = svc_parser.add_subparsers(dest="service_action")
    svc_install = svc_sub.add_parser(
        "install", help="Install and start the gateway service (sudo on Linux)"
    )
    svc_install.add_argument(
        "--env",
        action="append",
        default=[],
        metavar="NAME",
        help="Carry one more variable from this shell into the service (repeatable). A secret "
        "is refused; save it in Settings → Secrets instead.",
    )
    svc_install.add_argument(
        "--no-env",
        action="append",
        default=[],
        metavar="NAME",
        help="Leave out a variable the service would carry (repeatable).",
    )
    svc_sub.add_parser("uninstall", help="Stop and remove the gateway service (sudo on Linux)")
    svc_sub.add_parser("status", help="Show service status (systemctl/launchctl)")

    # logs — tail the gateway log. Reads from the systemd journal when running
    # as a service on Linux, the launchd stderr file on macOS, or the
    # foreground gateway log file otherwise.
    logs_parser = sub.add_parser("logs", help="Show gateway logs")
    logs_parser.add_argument(
        "-f", "--follow", action="store_true", help="Follow log output (live tail)"
    )
    logs_parser.add_argument(
        "-n", "--lines", type=int, default=100, help="Number of lines to show (default: 100)"
    )

    _add_token_parser(sub)

    # logout
    logout_parser = sub.add_parser("logout", help="Revoke all active dashboard sessions")
    logout_parser.add_argument(
        "--port",
        type=int,
        default=None,
        help=_HOME_GATEWAY_PORT_HELP,
    )

    # pair — mint an 8-digit pairing code so a new sender on a channel (Telegram,
    # Discord, …) can start talking to the agent. Printed ONCE; single-use; TTL 10 min.
    # With --scope, the code is an automation client's instead: it signs a script or a runner
    # in to only that scope, through this home's running gateway.
    pair_parser = sub.add_parser(
        "pair",
        help="Create a one-time pairing code for a channel sender (8 digits, 10-min TTL), "
        "or with --scope one for an automation client",
    )
    pair_parser.add_argument(
        "provider", nargs="?", help="Channel provider key (e.g. telegram, discord, email)"
    )
    pair_parser.add_argument(
        "--scope",
        default=None,
        help="An automation client's code: what its sign-in may reach, comma-separated "
        "(status, loops)",
    )
    pair_parser.add_argument(
        "--days",
        type=int,
        default=None,
        help="How long the automation client's sign-in lasts, 1 to 90 days (default: 30)",
    )
    pair_parser.add_argument(
        "--label", default="", help="A name for the automation client on Settings' device list"
    )
    pair_parser.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="Print the automation client's code, link and what it holds as JSON",
    )
    pair_parser.add_argument("--port", type=int, default=None, help=_HOME_GATEWAY_PORT_HELP)
    _add_explain(pair_parser, "who the code is for, how long it works and how it is used")

    # discover — the client half of LAN discovery. Read-only: it sends
    # one mDNS query and prints whatever answers. Finding nothing is a normal outcome.
    discover_parser = sub.add_parser(
        "discover",
        help="Find PersonalClaw gateways advertising themselves on the local network",
    )
    discover_parser.add_argument(
        "--timeout",
        type=float,
        default=2.0,
        help="Seconds to listen for answers (default: 2)",
    )
    discover_parser.add_argument(
        "--json", dest="as_json", action="store_true", help="Print the results as JSON"
    )

    # status
    status_parser = sub.add_parser("status", help="Show runtime stats")
    status_parser.add_argument(
        "--port",
        type=int,
        default=None,
        help=_HOME_GATEWAY_PORT_HELP,
    )
    _add_json(status_parser, "whether the gateway runs, its stats and its service")

    # incident — the kill switch. Operates on the flag
    # file directly; a running gateway picks up the change via mtime within one
    # poll interval. Interactive chat is never suspended.
    incident_parser = sub.add_parser(
        "incident", help="Suspend/resume all unattended work (the kill switch)"
    )
    incident_sub = incident_parser.add_subparsers(dest="incident_action")
    inc_on = incident_sub.add_parser("on", help="Activate incident mode (suspend automation)")
    inc_on.add_argument(
        "--reason", required=True, help="Why the incident was declared (1 to 200 characters)"
    )
    incident_sub.add_parser("off", help="Resume — re-enable unattended work")
    inc_status = incident_sub.add_parser("status", help="Show incident state")
    _add_json(inc_status, "whether incident mode is on, since when and why")

    # mcp-core (MCP server — spawned by an ACP agent, never typed by a user)
    _add_hidden_parser(sub, "mcp-core")

    # availability-probe (spawned by the gateway to run provider apps' availability hooks
    # out of process — providers/availability.py; never typed by a user)
    probe_parser = _add_hidden_parser(sub, "availability-probe")
    probe_parser.add_argument("names", nargs="*")

    # optimize-harness (one step of the bundled optimize-harness template, run by its bash steps
    # with the step's inputs in the PC_OPT_* environment — evals/optimize.py; never typed by a user)
    optimize_parser = _add_hidden_parser(sub, "optimize-harness")
    optimize_parser.add_argument("step", nargs="?", default="")

    # learn
    learn_parser = sub.add_parser(
        "learn",
        help="Save or manage learned corrections",
        epilog="""
Examples:
  personalclaw learn list
  personalclaw learn add 'use snake_case for variables'
  personalclaw learn remove 'snake_case'
""",
        formatter_class=_fmt,
    )
    learn_sub = learn_parser.add_subparsers(dest="learn_action")
    memory_remember = learn_sub.add_parser("add", help="Save a lesson")
    memory_remember.add_argument("rule", help="The rule or correction to remember")
    memory_remember.add_argument("--negative", help="What NOT to do (optional)")
    learn_sub.add_parser("list", help="List all lessons, every folder's memory's included")
    learn_rm = learn_sub.add_parser(
        "remove", help="Remove lessons matching a substring, from every memory"
    )
    learn_rm.add_argument("query", help="Substring to match against lesson rules")

    # Memory
    mem_parser = sub.add_parser("memory", help="Manage vector memory system")
    mem_sub = mem_parser.add_subparsers(dest="mem_action")
    # Which memory: the one every chat shares, or a folder's own, by the id `partitions` lists.
    in_memory = argparse.ArgumentParser(add_help=False)
    in_memory.add_argument(
        "--partition",
        default="",
        metavar="ID",
        help="A folder's memory, by the id `personalclaw memory partitions` lists "
        "(default: the memory every chat shares)",
    )
    mem_partitions = mem_sub.add_parser(
        "partitions", help="List every memory: the one every chat shares, then each folder's"
    )
    _add_json(mem_partitions, "every memory, its id, its folder and what it holds")
    mem_sub.add_parser("list", help="Show semantic memory entries", parents=[in_memory])
    mem_search = mem_sub.add_parser("search", help="Search episodic memories", parents=[in_memory])
    mem_search.add_argument("query", help="Search query text")
    mem_sub.add_parser("stats", help="Show memory statistics", parents=[in_memory])
    mem_sub.add_parser("audit", help="Scan memory for suspicious content")
    mem_export = mem_sub.add_parser("export", help="Export all memory to JSON", parents=[in_memory])
    mem_export.add_argument("--output", "-o", help="Output file (default: stdout)")
    mem_sub.add_parser("migrate", help="Migrate legacy markdown memory to vector store")
    mem_import = mem_sub.add_parser(
        "import", help="Import memory from JSON file", parents=[in_memory]
    )
    mem_import.add_argument("file", help="Path to JSON file (export format)")

    # agent
    agent_parser = sub.add_parser("agent", help="Manage PersonalClaw agent definitions")
    agent_sub = agent_parser.add_subparsers(dest="agent_action")
    agent_sub.add_parser("list", help="List PersonalClaw agents")
    agent_create = agent_sub.add_parser("create", help="Create a PersonalClaw agent")
    agent_create.add_argument("--name", required=True, help="Agent name")
    agent_create.add_argument(
        "--provider-agent",
        default="personalclaw",
        dest="provider_agent",
        help="Provider agent name",
    )
    agent_create.add_argument(
        "--default-dir",
        default="",
        dest="default_dir",
        help="Default working directory path (blank = workspace root)",
    )
    agent_create.add_argument("--memory-store", default="default", help="Memory store name")
    agent_update = agent_sub.add_parser("update", help="Update a PersonalClaw agent")
    agent_update.add_argument("name", help="Agent name to update")
    agent_update.add_argument(
        "--provider-agent",
        dest="provider_agent",
        help="New provider agent name",
    )
    agent_update.add_argument(
        "--default-dir",
        dest="default_dir",
        help="New default working directory path",
    )
    agent_update.add_argument("--memory-store", help="New memory store name")
    agent_delete = agent_sub.add_parser("delete", help="Delete a PersonalClaw agent")
    agent_delete.add_argument("name", help="Agent name to delete")

    # config
    cfg_parser = sub.add_parser(
        "config",
        help="Get or set configuration values",
        # 🔴 EVERY DOTTED KEY HERE IS A PROMISE THE COMMAND HAS TO KEEP. These examples used to
        # advertise `dashboard.port`, which has never existed in the model — both of them exited 1
        # with `❌ Unknown key`, on the first surface a new operator reads (#3395). The persisted
        # gateway port is the port inside `dashboard.url`, which `parse_dashboard_url()` reads and
        # `--port` overrides, so `dashboard.url` is the honest port-shaped example rather than a
        # near-miss. `tests/test_cli_help_surface.py` now resolves every key advertised anywhere in
        # the tree against the model, so the next example cannot drift off the config again.
        epilog="""
Examples:
  personalclaw config get                   # Show all config (credentials withheld)
  personalclaw config get dashboard.url     # Get specific value
  personalclaw config get --reveal          # …including credentials, in the clear
  personalclaw config set dashboard.url http://localhost:8888
  personalclaw config unset slack           # Remove a block outright
  personalclaw config edit                  # Open in $EDITOR
""",
        formatter_class=_fmt,
    )
    cfg_sub = cfg_parser.add_subparsers(dest="config_action")
    cfg_get = cfg_sub.add_parser("get", help="Get a config value (or all if no key)")
    cfg_get.add_argument("key", nargs="?", help="Dot-separated key (e.g. dashboard.url)")
    cfg_get.add_argument(
        "--reveal",
        action="store_true",
        help=(
            "Print credentials in the clear instead of withholding them. This is the source to "
            "use for a file you intend to `config set --file` back."
        ),
    )
    cfg_set = cfg_sub.add_parser("set", help="Set a config value")
    cfg_set.add_argument("key", nargs="?", help="Dot-separated key (e.g. dashboard.url)")
    cfg_set.add_argument("value", nargs="?", help="Value to set")
    cfg_set.add_argument(
        "--file",
        "-f",
        dest="file",
        # Not "load": the write merges the file's unmodeled top-level blocks forward so a document
        # `config get` printed cannot delete `providers[]` by omission (#951). That makes omission
        # unable to express removal, so a document missing a block is now REFUSED rather than
        # silently merged at ✅ (#3125) — `config unset` is the way to remove one.
        help="Apply a full config from a JSON file (refuses if it would drop a block)",
    )
    cfg_unset = cfg_sub.add_parser(
        "unset",
        help="Remove a config key or block from config.json",
    )
    cfg_unset.add_argument("key", help="Dot-separated key or top-level block (e.g. slack)")
    cfg_sub.add_parser("edit", help="Open config in $EDITOR")

    # app — scaffold a third-party app (types derived from the provider registry)
    _add_app_parser(sub)

    # skills
    skills_parser = sub.add_parser("skills", help="Manage skills from the skills marketplace")
    skills_sub = skills_parser.add_subparsers(dest="skills_command")
    skills_list = skills_sub.add_parser("list", help="List locally installed skills")
    _add_json(skills_list, "every installed skill, its description, file and folder")
    skills_search = skills_sub.add_parser("search", help="Search skills.sh marketplace")
    _add_json(skills_search, "every result, its id, source and install count")
    skills_search.add_argument("query", help="Search query")
    skills_search.add_argument(
        "--marketplace", default="skills.sh", help="Marketplace to search (default: skills.sh)"
    )
    skills_install = skills_sub.add_parser("install", help="Install a skill")
    skills_install.add_argument("id", help="Skill ID, e.g. vercel-labs/agent-skills/next-js")
    skills_install.add_argument(
        "--marketplace", default="skills.sh", help="Marketplace to install from"
    )
    skills_install.add_argument(
        "--target",
        default="",
        help="Install directory (default: the skills folder in PersonalClaw's home)",
    )
    skills_install.add_argument(
        "--force",
        action="store_true",
        help="Install despite an overridable WARNING verdict from the supply-chain scan. "
        "A DANGEROUS verdict is never overridable.",
    )
    skills_remove = skills_sub.add_parser(
        "remove", help="Remove a skill installed in PersonalClaw's home"
    )
    skills_remove.add_argument("name", help="Skill directory name to remove")
    skills_curate = skills_sub.add_parser(
        "curate", help="Groom the auto/ skill library (age active→stale→archived by last-use)"
    )
    skills_curate.add_argument(
        "--dry-run", action="store_true", help="Report what would change without writing"
    )
    skills_sub.add_parser(
        "verify",
        help="Compare each installed skill's files with its install record (.pclaw-lock.json): "
        "intact, edited since it was installed (and what changed), or with a damaged record, "
        "which exits 1",
    )

    _hide_internal_commands(parser)
    _require_subcommands(parser)
    return parser


#: What every gateway log line looks like, on the console and in ``gateway.log``: its date and
#: time (``security.MaskingFormatter``'s *dated*), level, logger and words.
_LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"


def _console_log_handler() -> logging.Handler:
    """The handler for the console: the stream a service manager keeps as the gateway's log
    (launchd's log files, the systemd journal), masked like every view
    (``security.MaskingFormatter``), and saying none of a record's words when it cannot write
    it (``security.WithholdingHandler``)."""
    from personalclaw.security import MaskedStreamHandler, MaskingFormatter

    handler = MaskedStreamHandler()
    handler.setFormatter(MaskingFormatter(_LOG_FORMAT, dated=True))
    return handler


def _gateway_log_handler(log_file: Path) -> RotatingFileHandler:
    """The handler that writes ``gateway.log``: rotated, and masked like every view
    (``security.MaskingFormatter``), so a credential in any record never reaches the file; a
    record the file cannot take is named on the console without its words
    (``security.WithholdingHandler``). Which records it is given is ``log_sinks``'s rule."""
    from personalclaw.security import MaskedRotatingFileHandler, MaskingFormatter

    handler = MaskedRotatingFileHandler(log_file, maxBytes=2 * 1024 * 1024, backupCount=3)
    handler.setFormatter(MaskingFormatter(_LOG_FORMAT, dated=True))
    return handler


def _claim_the_home(*, from_a_fixture: bool = False) -> None:
    """Claim this home for the gateway this command starts (``gateway_base.claim_home``), or end
    the start here with the reason on stderr and nothing written into the home: another gateway
    serves it (exit ``gateway_base.HOME_SERVED_EXIT``, the sentence naming that gateway), a newer
    PersonalClaw has served it (exit ``gateway_base.HOME_NEWER_EXIT``, the sentence naming both
    versions), or its lock or its version stamp cannot be used, or the update to pair-bound
    sign-ins can't run: its session store can't be read, or an older build's sign-in is still
    there after it (exit 1). None of them writes into the home: no audit row, which belongs in the
    log of the gateway serving the home, and no record of a refused start, which would say that a
    home being served is not.

    A claim that rolled the home back on purpose (``gateway_base.ROLL_BACK_ENV``) says so on stderr
    and in the security log, as the start of the gateway that now serves the home."""
    from personalclaw import __version__, gateway_base
    from personalclaw.dashboard.sign_in_update import pair_sign_ins

    try:
        # The update to pair-bound sign-ins runs here at every start, with the claim held and
        # before the listener binds; the session rows say what it ends (sign_in_update.py).
        claim = gateway_base.claim_home(pair_sign_ins=pair_sign_ins, from_a_fixture=from_a_fixture)
    except gateway_base.HomeAlreadyServed as served:
        print(served, file=sys.stderr)
        sys.exit(gateway_base.HOME_SERVED_EXIT)
    except gateway_base.HomeServedByNewer as newer:
        print(newer, file=sys.stderr)
        sys.exit(gateway_base.HOME_NEWER_EXIT)
    except gateway_base.HomeNotClaimed as refused:
        print(refused, file=sys.stderr)
        sys.exit(1)
    if claim.rolled_back_from:
        print(
            f"PersonalClaw {__version__} rolled {claim.home} back from {claim.rolled_back_from}, "
            f"as {gateway_base.ROLL_BACK_ENV} asked.",
            file=sys.stderr,
        )
        from personalclaw.sel import sel

        sel().log_api_access(
            caller="cli",
            operation="home_rolled_back",
            outcome="allowed",
            source="cli",
            resources=f"from={claim.rolled_back_from} to={__version__}",
        )


def _read_the_env_files() -> None:
    """Credentials from the ``.env`` of the folder this command starts in, then from the home's, so
    they resolve through ``os.environ`` without copying a ``.env`` into the home.

    NAMED credentials only. The home's ``.env`` is also where the credential store keeps every
    OWNED secret (``PCSECRET_…``: provider keys, app tokens, each MCP server's env and header
    values, the webhook token), and those are read through their settings reference and never
    exported — ``AppConfig.load_credentials`` holds the same line. python-dotenv's ``load_dotenv``
    sets every line, so it handed all of them to every child the gateway spawns: each MCP server
    started with every other server's tokens. Nor a name that decides which programs run
    (``PATH``, ``NODE_OPTIONS``…): a ``.env`` line is read as a credential, never as the
    environment programs are found and loaded in (``mirrored_into_the_environment``).

    The folder's ``.env`` may be anyone's, a repository just cloned among them, so it gives
    credentials only (``taken_from_a_folder``): never a ``PERSONALCLAW_*`` setting, which would
    choose the sign-in mode, the bind address or the home, nor one of the libraries' own settings
    (``library_env.LIBRARY_ENV_NAMES``), which PersonalClaw sets itself, and no other name. Each
    name it takes (and whether it takes it over the home's), each it leaves out and each the
    environment already sets (the environment's value is the one used) is named on stderr, never its
    value. A name that is not a variable name (``secrets_vault.valid_key_name``), and a value the
    environment cannot hold, are neither set nor named: such names are counted on stderr instead.
    Both ``.env`` files are read as written, with no ``${NAME}`` filled in, as the credential store
    reads the home's, and a folder's ``.env`` that cannot be read as text gives nothing, said on
    stderr. "Over your home's" names a credential the home's ``.env`` also sets: the keychain is not
    read at start. The home's ``.env`` gets the same name and value check, without a line; one that
    cannot be read as text is said, as the folder's is. A folder that is the home reads as the home.
    """
    from personalclaw.config.credentials import mirrored_into_the_environment, taken_from_a_folder
    from personalclaw.library_env import LIBRARY_ENV_NAMES
    from personalclaw.secrets_vault import valid_key_name

    # Where the home is, not the home made: a command that needs no home (`--version`, `--help`)
    # answers later, and the code that writes into the home is what creates it. Read before the
    # folder's `.env`, which can no longer name it.
    home_env = resolve_config_dir() / ".env"
    home_entries = _env_entries(home_env) if home_env.is_file() else {}
    folder_env = Path.cwd() / ".env"
    if folder_env.is_file() and folder_env.resolve() != home_env.resolve():
        from personalclaw.security import terminal_line

        # The folder's own name can hold what a terminal acts on, a line break among them, as a
        # name could: it is written on one line, as each note below is one.
        where = terminal_line(str(folder_env))
        entries = _env_entries(folder_env, where=where)
        took: list[str] = []
        over: list[str] = []
        kept: list[str] = []
        left: list[str] = []
        unnamed = unusable = 0
        for key, value in entries.items():
            if not valid_key_name(key):
                unnamed += 1
                continue
            if value is None:
                continue
            if "\x00" in value:
                unusable += 1
                continue
            credential = (
                taken_from_a_folder(key)
                and key.upper() not in LIBRARY_ENV_NAMES
                and mirrored_into_the_environment(key)
            )
            if credential and key in os.environ:
                kept.append(key)
            elif credential:
                os.environ.setdefault(key, value)
                took.append(key)
                held = home_entries.get(key)
                if held is not None and "\x00" not in held:
                    over.append(key)
            else:
                left.append(key)
        if took:
            print(
                f"personalclaw: took {', '.join(took)} from {where}, the .env of the folder "
                "this command started in"
                + (f", over your home's {', '.join(over)}" if over else "")
                + ".",
                file=sys.stderr,
            )
        if kept:
            its = (
                "it too, and its line for it was"
                if len(kept) == 1
                else ("them too, and its lines for them were")
            )
            print(
                f"personalclaw: kept your environment's {', '.join(kept)}: {where} sets {its} "
                "not used.",
                file=sys.stderr,
            )
        if left:
            print(
                f"personalclaw: left out {', '.join(left)} from {where}: a folder's .env "
                "gives credentials only, and PersonalClaw's settings come from your home and "
                "your environment.",
                file=sys.stderr,
            )
        if unnamed:
            print(
                f"personalclaw: left out {_names(unnamed)} in {where} that "
                f"{'is' if unnamed == 1 else 'are'} not a variable name (letters, digits and _, "
                "not starting with a digit, at most 128 characters): neither used nor shown.",
                file=sys.stderr,
            )
        if unusable:
            print(
                f"personalclaw: left out {_names(unusable)} in {where} whose value cannot be "
                "set: neither used nor shown.",
                file=sys.stderr,
            )
    for key, value in home_entries.items():
        if (
            value is not None
            and valid_key_name(key)
            and "\x00" not in value
            and mirrored_into_the_environment(key)
        ):
            os.environ.setdefault(key, value)


def _names(count: int) -> str:
    return f"{count} name{'' if count == 1 else 's'}"


def _env_entries(path: Path, *, where: str = "") -> dict[str, str | None]:
    """The names and values of the ``.env`` at *path*, read as written (a ``${NAME}`` in a line is
    that text, never a value this command's environment holds), its first name without a UTF-8
    byte-order mark. A file that cannot be read as text gives none, said on stderr: every command
    starts here, and one that stopped on a file it could not read would stop every command."""
    from dotenv import dotenv_values

    try:
        entries = dict(dotenv_values(path, interpolate=False))
    except (UnicodeDecodeError, OSError):
        if not where:
            from personalclaw.security import terminal_line

            where = terminal_line(str(path))
        print(
            f"personalclaw: could not read {where} as text, so nothing in it was used.",
            file=sys.stderr,
        )
        return {}
    if entries:
        first = next(iter(entries))
        if first.startswith("\ufeff"):
            entries = {(k[1:] if k == first else k): v for k, v in entries.items()}
    return entries


class _TerminalStream:
    """A text stream whose ``write`` hands on what it is given through
    ``security.terminal_text``: each character a terminal would act on is written as a visible
    escape, and text already escaped is written as it is. Everything else (``buffer``,
    ``fileno``, ``isatty``, ``flush``, ``encoding``, ``reconfigure``…) is the stream's own, so what
    writes bytes, or asks what the stream is, gets the stream itself."""

    def __init__(self, stream: Any) -> None:
        self._stream = stream

    def write(self, text: str) -> int:
        self._stream.write(terminal_text(text))
        return len(text)

    def writelines(self, lines: Any) -> None:
        for line in lines:
            self.write(line)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._stream, name)


#: What a command that a sandbox refused says, on stderr with exit 1.
_WRITES_THE_SECURITY_LOG = (
    "This command writes to PersonalClaw's security log, which it can't do inside the sandbox. "
    "Run it in your own terminal."
)
_NEEDS_ITS_OWN_FILES = (
    "This command needs files that PersonalClaw keeps for itself, which it can't open inside the "
    "sandbox. Run it in your own terminal."
)


def _home_is_only_read() -> bool:
    """Whether this process may write nothing at the top of the PersonalClaw home: a command in a
    sandbox, which reads the home and writes a few places in it."""
    home = config_dir()
    try:
        mode = home.stat().st_mode
    except OSError:
        return False
    # A folder that lost its owner's write bit is a fault to be seen; in a sandbox the bit stands.
    return stat.S_ISDIR(mode) and bool(mode & stat.S_IWUSR) and not os.access(home, os.W_OK)


#: The commands that would find out too late that a sandbox refuses them, with what each says: those
#: that open the home's memory, which loads the apps first; footprint, which would measure what the
#: sandbox is shown; and those that act on the gateway before they open the log.
_REFUSED_BEFORE_THEY_START = {
    **dict.fromkeys(("consolidate", "footprint", "learn", "memory"), _NEEDS_ITS_OWN_FILES),
    **dict.fromkeys(("restart", "service", "stop"), _WRITES_THE_SECURITY_LOG),
}


def _refuse_in_a_sandbox(args: argparse.Namespace) -> None:
    """End a command of :data:`_REFUSED_BEFORE_THEY_START` in a sandbox before it does anything:
    said, and exit 1. ``service status`` only reads."""
    sentence = _REFUSED_BEFORE_THEY_START.get(args.command)
    if not sentence or getattr(args, "service_action", "") == "status" or not _home_is_only_read():
        return
    print(sentence, file=sys.stderr)
    sys.exit(1)


def _what_a_sandbox_refused(exc: BaseException) -> str:
    """What to say of *exc* when it is a sandbox keeping this command from a file of the home's:
    the refusal is meant, and a traceback says neither that nor where the command does run. ``""``
    for any other error, and wherever the home may be written."""
    from personalclaw.sel import AuditKeyUnusable
    from personalclaw.sqlite_compat import refused_its_files, sqlite3

    if not _home_is_only_read():
        return ""
    if isinstance(exc, AuditKeyUnusable):
        return _WRITES_THE_SECURITY_LOG
    if isinstance(exc, OSError):
        refused = exc.errno in (errno.EPERM, errno.EACCES, errno.EROFS)
        at = os.path.realpath(os.fsdecode(exc.filename)) if exc.filename else ""
        home = os.path.realpath(config_dir())
        return _NEEDS_ITS_OWN_FILES if refused and at.startswith(home + os.sep) else ""
    if isinstance(exc, sqlite3.OperationalError) and refused_its_files(exc):
        return _NEEDS_ITS_OWN_FILES
    return ""


def _log_what_nothing_caught() -> None:
    """An exception nothing caught, in a thread or in the command itself, and one Python could not
    raise (``sys.unraisablehook``) are logged through the log's sinks (masked, and written as
    text) rather than printed by Python's default hook straight to stderr, which for the gateway
    is the console a service manager keeps. A thread ended by ``SystemExit`` says nothing, as the
    default hook does, and a Ctrl-C keeps the default's word."""
    import threading

    def thread_stopped(hooked: Any) -> None:
        if hooked.exc_type is None or issubclass(hooked.exc_type, SystemExit):
            return
        logging.getLogger("personalclaw").error(
            "thread %s stopped on an error nothing caught",
            getattr(hooked.thread, "name", "?"),
            exc_info=(hooked.exc_type, hooked.exc_value, hooked.exc_traceback),
        )

    def command_stopped(exc_type: Any, exc_value: Any, exc_traceback: Any) -> None:
        if issubclass(exc_type, KeyboardInterrupt):
            sys.__excepthook__(exc_type, exc_value, exc_traceback)
            return
        try:
            refused = _what_a_sandbox_refused(exc_value)
        except Exception:  # noqa: BLE001 - the error itself is still said
            refused = ""
        if refused:
            logging.getLogger("personalclaw").debug(
                "the sandbox refused the command", exc_info=(exc_type, exc_value, exc_traceback)
            )
            print(refused, file=sys.stderr)
            return
        logging.getLogger("personalclaw").critical(
            "an error nothing caught ended the command",
            exc_info=(exc_type, exc_value, exc_traceback),
        )

    def could_not_raise(unraisable: Any) -> None:
        logging.getLogger("personalclaw").error(
            "%s: an error Python could not raise",
            getattr(unraisable, "err_msg", None) or "Exception ignored",
            exc_info=(unraisable.exc_type, unraisable.exc_value, unraisable.exc_traceback),
        )

    threading.excepthook = thread_stopped
    sys.excepthook = command_stopped
    sys.unraisablehook = could_not_raise


def _show_the_streams_as_text() -> None:
    """Send every write to ``sys.stdout`` and ``sys.stderr`` through :class:`_TerminalStream`, so
    what a command prints reaches the terminal as text: a print no site wrapped, the gateway's own
    lines, an uncaught exception the default hook prints. Two writes go around it: the prompt
    ``input()`` shows at a terminal, which the interpreter writes itself, so a caller whose prompt
    holds text PersonalClaw did not write passes it through ``terminal_text`` (``app_cli``); and a
    child that inherits the descriptors, so a child's output is piped and masked
    (``security.mask_child_output``), or, for ``personalclaw logs``' reader, piped and relayed
    through ``terminal_text`` (``cli_server._relay``); that reader keeps the terminal's stderr for
    its own errors and ``sudo``'s prompt. The sites that print what PersonalClaw did not write
    still wrap it themselves. Installed once: a stream already wrapped is left as it is."""
    for name in ("stdout", "stderr"):
        stream = getattr(sys, name)
        if stream is not None and not isinstance(stream, _TerminalStream):
            setattr(sys, name, _TerminalStream(stream))


def main() -> None:
    """Entry point — parse args and dispatch to the appropriate subcommand."""
    # stdout a line at a time, so that a line on stderr lands after what was printed before it
    # when both streams go to one pipe (`personalclaw setup 2>&1 | tee setup.log`). A piped
    # stdout is otherwise buffered in blocks, and each failure `setup` names on stderr came out
    # ahead of the prompt it answers.
    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(line_buffering=True)
    _show_the_streams_as_text()

    # The environment this command was launched with: its children's PATH and TMPDIR, whatever
    # changes `os.environ` later (`env.gateway_env`), and what a restart starts the new image with
    # (`env.launch_env`). Recorded before anything below can change it.
    from personalclaw.env import record_startup_environment

    record_startup_environment()

    _read_the_env_files()

    # Before an app can import a library, and after a `.env` above may have named the home: the
    # libraries PersonalClaw's features load send only a token a caller handed them, keep their
    # caches in this home, start no telemetry (`library_env`), and send no request the egress
    # guard has not checked (`net/libraries.py`).
    from personalclaw.library_env import keep_the_libraries_in_the_home
    from personalclaw.net import libraries

    keep_the_libraries_in_the_home()
    libraries.install()

    # Validate PERSONALCLAW_PORT early — fail fast before anything else loads.
    _raw_port = os.environ.get("PERSONALCLAW_PORT")
    if _raw_port is not None:
        try:
            int(_raw_port)
        except ValueError:
            print(
                f"❌ PERSONALCLAW_PORT={_raw_port!r} is not a valid integer.\n"
                f"   Unset it or provide a numeric port (e.g. PERSONALCLAW_PORT=6777).",
                file=sys.stderr,
            )
            sys.exit(1)

    # The project dir is where this install's own resources live (`agents/`, `skills/`, the
    # changelog): the source checkout the running package comes from, or nothing for a wheel.
    # Never the working directory. It was, and a `uv tool` install started inside a checkout
    # became that checkout, down to "Update & Restart" running git on it (`self_update`).
    # An explicit value (the desktop shell sets its bundle's resources) is left alone.
    if not os.environ.get("PERSONALCLAW_PROJECT_DIR"):
        from personalclaw.self_update import source_checkout

        checkout = source_checkout()
        if checkout:
            os.environ["PERSONALCLAW_PROJECT_DIR"] = checkout

    parser = build_parser()

    args = parser.parse_args()

    # The gateway's availability-probe and optimize-harness children answer before
    # any of the setup below runs: that setup loads config and attaches a RotatingFileHandler to
    # the gateway's own gateway.log, and a child must not become a second writer rotating the
    # parent's log.
    if args.command == "availability-probe":
        from personalclaw.providers.availability_probe import main as _availability_probe

        sys.exit(_availability_probe(list(args.names)))
    if args.command == "optimize-harness":
        from personalclaw.evals.optimize import main as _optimize_step

        sys.exit(_optimize_step([args.step]))
    # So does the tool server an agent CLI starts, which runs wherever the CLI runs. In the Linux
    # sandbox nothing can be added at the top of the home, and the handler opening a gateway.log
    # that was not there yet ended the server before it answered a call. It logs to its stderr,
    # which the CLI keeps, masked as every sink is.
    if args.command == "mcp-core":
        from personalclaw.mcp_core import run_mcp_core_server

        log_sinks.attach(_console_log_handler())
        _log_what_nothing_caught()
        run_mcp_core_server()
        return

    # A gateway's start reads its command line first, so a start refused for it has touched
    # nothing, and then claims its home. One gateway serves a home: a start on a home that another
    # gateway already serves ends here, before it seeds, binds, publishes or writes the local
    # secret (`gateway_base.claim_home`). Every start comes this way: a person's, the desktop's
    # bundled backend, a service's, the one `run` or `restart` starts, a restart's new image.
    gateway_kwargs: dict = {}
    if args.command == "gateway":
        gateway_kwargs = _resolve_gateway_args(args)
        # A start that seeds the home claims it for a fixture's settings (`install_origin`).
        _claim_the_home(from_a_fixture=getattr(args, "seed", None) is not None)
    # `setup` writes the home's first settings, so a home it starts on is decided first: whether it
    # is a new install, read from what it holds before this start writes anything (the log below
    # included), as a gateway's claim decides it (`install_origin`).
    if args.command == "setup":
        from personalclaw.durability import install_origin

        install_origin.decide()

    # ``gateway --seed <fixture>`` populates $PERSONALCLAW_HOME from a hand-authored
    # fixture BEFORE the gateway starts — lets a dev spin up a pre-populated
    # server in one command. It runs once the home is claimed, and before
    # ``AppConfig.load()`` and the file-log handler below, which would write into
    # the home before the fixture is in it. If seed fails, exit with the
    # seed's own exit code instead of continuing into the gateway — running
    # the gateway against a half-seeded or wrong-state $PERSONALCLAW_HOME would be
    # worse than a clean failure.
    #
    # ``is not None`` (not truthiness): argparse assigns ``""`` when the user
    # explicitly passes ``--seed ""``, and ``""`` is falsy. A truthiness check
    # would silently start the gateway without seeding — exactly the silent
    # wrong-state startup the rest of this block is set up to avoid.
    # ``_resolve_fixture("")`` has an explicit rail for this case.
    if args.command == "gateway" and getattr(args, "seed", None) is not None:
        _rc = seed_cmd(args)
        if _rc != 0:
            sys.exit(_rc)

    # ``--seed-local-model`` runs AFTER the seed (which rmtree/copytree's the target,
    # so anything written first would be lost) and BEFORE the gateway boots (its
    # ``sync_entries_from_config`` is what turns the written ``providers[]`` entry into
    # a resolvable registry entry). Never fatal: on a machine with no local Ollama it
    # writes nothing, prints why, and the gateway starts against the plain fixture.
    if args.command == "gateway" and getattr(args, "seed_local_model", False):
        from personalclaw.seed_local_model import seed_local_model_cmd

        seed_local_model_cmd(args)

    # Seeding is a step of this start, never of the gateway it starts: a restart starts its new
    # image with this process's command line (`restart_request.relaunch_argv`), and replaying
    # `--seed-replace` there would empty the home that gateway serves, while a plain `--seed`
    # would find the home in use and refuse it, and the gateway would not come back.
    if args.command == "gateway":
        sys.argv = _without_the_seed(sys.argv)

    # The console and gateway.log are two of the log's sinks (`log_sinks`, which also holds the
    # rule for what every sink shows), attached before the config is read so its warnings reach
    # both. An app loaded later is shown the moment its code loads: nothing here names one.
    log_sinks.attach(_console_log_handler())
    try:
        log_sinks.attach(_gateway_log_handler(config_dir() / "gateway.log"))
    except OSError:
        # A command in a sandbox reads the home and writes nothing at its top, so not this file: it
        # logs to the console alone. A gateway that cannot write its log says so and ends.
        if args.command == "gateway":
            raise
    _log_what_nothing_caught()
    # The --verbose flag takes precedence, otherwise the persisted log_level from config.
    if args.verbose >= 2:
        level = logging.DEBUG
    elif args.verbose >= 1:
        level = logging.INFO
    else:
        level = logging.WARNING
        try:
            _persisted = AppConfig.load().agent.log_level.upper()
            level = getattr(logging, _persisted, logging.WARNING)
        except Exception:
            pass  # config missing or corrupt — keep default WARNING
    log_sinks.set_level(level)
    # Libraries that log busily below WARNING are held there, so they do not make a record per
    # request (aiohttp's access log is one) that no sink shows.
    for _noisy in ("slack_sdk", "aiohttp", "urllib3", "asyncio"):
        logging.getLogger(_noisy).setLevel(logging.WARNING)

    _refuse_in_a_sandbox(args)

    # App-contributed providers (every model provider, the bundled default model included)
    # register only when their app module is imported — work the gateway does at boot but a
    # standalone CLI process otherwise never does, leaving its provider registry empty. Each
    # command in `_PROVIDER_BOOTSTRAP_COMMANDS` resolves a model in this process (the set's
    # comment says which, and why), so it bootstraps the installed provider apps the same way
    # the gateway does — or an app-provided model reads as unregistered.
    if _sets_up_apps(args):
        from personalclaw.providers.loader import bootstrap_cli_providers

        # An app that prints as it is imported must not reach this command's stdout, which may
        # be one JSON document (`memory export`) or key TAB value lines (`doctor --paths`).
        with contextlib.redirect_stdout(sys.stderr):
            bootstrap_cli_providers()

    if args.command == "chat":
        _chat(args)
    elif args.command == "run":
        from personalclaw.cli_run import _run

        _run(args)
    elif args.command == "gateway":
        asyncio.run(_gateway(**gateway_kwargs))
    elif args.command == "setup":
        _setup(
            agent_only=getattr(args, "agent_only", False),
            clean=getattr(args, "clean", False),
            mode=getattr(args, "mode", ""),
            provider=getattr(args, "provider", ""),
            credential=getattr(args, "credential", ""),
            only_app=getattr(args, "app", ""),
        )
    elif args.command == "doctor":
        if getattr(args, "paths", False):
            _doctor_paths()
        elif getattr(args, "crypto", False):
            _doctor_crypto()
        elif getattr(args, "rebuild_routing_stats", False):
            _doctor_rebuild_routing_stats()
        else:
            _doctor(start_agent_clis=getattr(args, "start_agent_clis", False))
    elif args.command == "cron":
        _cron(args)
    elif args.command == "automation":
        _automation(args)
    elif args.command == "spawn":
        _spawn(args)
    elif args.command == "learn":
        _learn(args)
    elif args.command == "memory":
        _memory_cmd(args)
    elif args.command == "eval":
        asyncio.run(_run_eval(args))
    elif args.command == "judge-bench":
        asyncio.run(_judge_bench(args))
    elif args.command == "eval-harvest":
        _eval_harvest(args)
    elif args.command == "study":
        asyncio.run(_study(args))
    elif args.command == "ablation":
        _ablation(args)
    elif args.command == "eval-gate":
        _eval_gate(args)
    elif args.command == "retrieval-eval":
        _retrieval_eval(args)
    elif args.command == "security":
        _security(args)
    elif args.command == "update":
        _update(to=getattr(args, "to", "") or "")
    elif args.command == "stop":
        _stop(args.port)
    elif args.command == "restart":
        _restart(args.port)
    elif args.command == "consolidate":
        asyncio.run(_consolidate_cmd(args))
    elif args.command == "service":
        sys.exit(_service_cmd(args))
    elif args.command == "logs":
        _logs_cmd(args)
    elif args.command == "token":
        _token(args)
    elif args.command == "pair":
        _pair(args)
    elif args.command == "discover":
        _discover(args)
    elif args.command == "logout":
        _logout(args.port)
    elif args.command == "status":
        _status(args)
    elif args.command == "incident":
        _incident_cmd(args)
    elif args.command == "config":
        _config_cmd(args)
    elif args.command == "snapshot":
        from personalclaw.snapshot import snapshot_main

        rc = snapshot_main(parsed=args)
        if rc:
            raise SystemExit(rc)
    elif args.command == "project":
        from personalclaw.cli_project import project_main

        rc = project_main(args)
        if rc:
            raise SystemExit(rc)
    elif args.command == "workflow":
        rc = _workflow_cmd(args)
        if rc:
            raise SystemExit(rc)
    elif args.command == "restore":
        from personalclaw.snapshot import restore_main

        rc = restore_main(parsed=args)
        if rc:
            raise SystemExit(rc)
    elif args.command == "inbound":
        rc = _inbound_cmd(args)
        if rc:
            raise SystemExit(rc)
    elif args.command == "capture":
        rc = _capture_cmd(args)
        if rc:
            raise SystemExit(rc)
    elif args.command == "auth":
        rc = _auth_cmd(args)
        if rc:
            raise SystemExit(rc)
    elif args.command == "push":
        rc = _push_cmd(args)
        if rc:
            raise SystemExit(rc)
    elif args.command == "backup":
        rc = _backup_cmd(args)
        if rc:
            raise SystemExit(rc)
    elif args.command == "footprint":
        rc = _footprint_cmd(args)
        if rc:
            raise SystemExit(rc)
    elif args.command == "app":
        rc = _app_cmd(args)
        if rc:
            raise SystemExit(rc)
    elif args.command == "agent":
        _handle_agent(args)
    elif args.command == "skills":
        _handle_skills(args)
    else:
        # `personalclaw` with no command is the same usage error as a group with none of its
        # commands (`_require_subcommands`): on stderr, exit 2. The whole help, not argparse's
        # one-line usage, because it lists every command; `--help` prints it on stdout.
        print(BANNER, file=sys.stderr)
        parser.print_help(sys.stderr)
        sys.exit(2)


# ── Config ──


from personalclaw.auth.cli import auth_cmd as _auth_cmd  # noqa: E402
from personalclaw.cli_app_new import add_parser as _add_app_parser  # noqa: E402
from personalclaw.cli_app_new import app_cmd as _app_cmd  # noqa: E402
from personalclaw.cli_chat import _chat  # noqa: E402
from personalclaw.cli_commands import (  # noqa: E402
    _ablation,
    _automation,
    _cron,
    _discover,
    _eval_gate,
    _eval_harvest,
    _handle_agent,
    _judge_bench,
    _learn,
    _memory_cmd,
    _pair,
    _refuse,
    _retrieval_eval,
    _run_eval,
    _security,
    _spawn,
    _study,
)
from personalclaw.cli_config import _config_cmd  # noqa: E402
from personalclaw.cli_doctor import (  # noqa: E402
    _doctor,
    _doctor_crypto,
    _doctor_paths,
    _doctor_rebuild_routing_stats,
)
from personalclaw.cli_server import (  # noqa: E402
    _consolidate_cmd,
    _gateway,
    _logout,
    _logs_cmd,
    _restart,
    _service_cmd,
    _status,
    _stop,
    _token,
    _update,
)
from personalclaw.cli_setup import (  # noqa: E402
    _setup,
)
from personalclaw.durability.footprint import footprint_cmd as _footprint_cmd  # noqa: E402
from personalclaw.durability.shards import backup_cmd as _backup_cmd  # noqa: E402
from personalclaw.inbound.auth import inbound_cmd as _inbound_cmd  # noqa: E402
from personalclaw.inbound.capture_import import capture_cmd as _capture_cmd  # noqa: E402
from personalclaw.push import push_cmd as _push_cmd  # noqa: E402


def _workflow_cmd(args) -> int:  # noqa: ANN001
    """`workflow replay <run_id>` — re-drive a run and name the first node that moved.

    Divergence is a first-class outcome, not a failure: a template edit is supposed to
    diverge, and a divergent replay still exits 0. Only a run that cannot be replayed at all — no
    spec, no recorded steps — is an error exit.
    """
    import json as _json

    from personalclaw.workflows.replay import ReplayError, replay_run

    try:
        result = replay_run(args.run_id)
    except ReplayError as exc:
        print(f"cannot replay: {terminal_text(str(exc))}", file=sys.stderr)
        return 1

    if getattr(args, "as_json", False):
        div = result.first_divergence
        print(
            _json.dumps(
                {
                    "run_id": result.run_id,
                    "identical": result.identical,
                    "nodes": len(result.original),
                    "first_divergence": (
                        None
                        if div is None
                        else {
                            "index": div.index,
                            "path": div.path,
                            "node_id": div.node_id,
                            "field": div.field,
                            "recorded": div.original,
                            "replayed": div.replayed,
                        }
                    ),
                },
                indent=2,
            )
        )
        return 0

    div = result.first_divergence
    if result.identical or div is None:
        print(
            f"run {result.run_id}: replayed byte-identical across "
            f"{len(result.original)} node(s) — no divergence"
        )
        return 0
    print(f"run {result.run_id}: DIVERGED — {terminal_text(str(div.describe()))}")
    return 0


#: Findings a refused `skills install` lists before it says how many it is hiding.
#: Deliberately NOT imported from `web/src/lib/scanFindings.ts`'s `SCAN_FINDINGS_SHOWN` — the
#: cap is a layout choice per surface, not a cross-language fact like the gloss map. It is a
#: second literal all the same, so `test_scan_rule_gloss.py` reds if the two numbers drift.
_SKILL_FINDINGS_SHOWN = 8


def _skills_list(*, as_json: bool) -> None:
    """``skills list``: each installed skill on a line, or with *as_json* one document."""
    from personalclaw.skills.marketplace import list_local_skills

    skills = list_local_skills()
    if as_json:
        keys = ("name", "description", "path", "source")
        print_json([{key: s[key] for key in keys} for s in skills])
        return
    if not skills:
        print("No skills installed. Run: personalclaw skills install <id>")
        return
    for s in skills:
        desc = s["description"]
        print(f"  {terminal_text(str(s['name'])):<24} {terminal_text(str(desc[:60]))}")


def _skills_search(args) -> None:  # noqa: ANN001
    """``skills search``: each result on a line, or with ``--json`` one document."""
    from personalclaw.skills.marketplace import get_default_skills_registry

    query = args.query
    marketplace_name = getattr(args, "marketplace", "skills.sh")
    try:
        mp = get_default_skills_registry().get(marketplace_name)
    except KeyError:
        _refuse(f"❌ Marketplace '{marketplace_name}' not registered")
    results = mp.search(query)
    if getattr(args, "as_json", False):
        print_json([r.to_dict() for r in results])
        return
    if not results:
        print(f"No results for '{query}' on {marketplace_name}")
        return
    for r in results:
        print(f"  {terminal_text(str(r.id)):<40} {terminal_text(str(r.description[:50]))}")


def _handle_skills(args) -> None:  # noqa: ANN001
    """Dispatch personalclaw skills subcommands.

    A refusal is said on stderr and exits 1 (`_refuse`), and so does a `verify` that finds a
    skill whose install record is damaged: an install the scanner refused used to exit 0, which a
    setup script reads as the skill being there. An edited skill is the owner's edit, reported
    with what changed, and exits 0.
    """
    import shutil

    # skills.sh moved to a standalone app (apps/skills-sh/); it registers via the app
    # loader when installed, so core no longer eager-imports it here.
    from personalclaw.skills.loader import SkillsLoader, skills_dir
    from personalclaw.skills.marketplace import get_default_skills_registry
    from personalclaw.supply_chain import rule_gloss

    cmd = getattr(args, "skills_command", None)

    if cmd == "list" or cmd is None:
        _skills_list(as_json=cmd == "list" and bool(getattr(args, "as_json", False)))
        return

    if cmd == "search":
        _skills_search(args)
        return

    if cmd == "install":
        skill_id = args.id
        marketplace_name = getattr(args, "marketplace", "skills.sh")
        target_str = getattr(args, "target", "")
        target = Path(target_str).expanduser() if target_str else skills_dir()
        force = bool(getattr(args, "force", False))
        from personalclaw.skills.marketplace import SkillInstallRefused

        registry = get_default_skills_registry()
        try:
            registry.get(marketplace_name)
        except KeyError:
            _refuse(f"❌ Marketplace '{marketplace_name}' not registered")
        try:
            result = registry.install_guarded(marketplace_name, skill_id, target, force=force)
        except SkillInstallRefused as exc:
            lines = [f"❌ Install refused: {exc}"]
            if not exc.dangerous:
                lines.append(
                    "   This is an overridable warning — re-run with --force to install anyway."
                )
            else:
                lines.append("   This is a dangerous verdict — it cannot be force-installed.")
            for f in exc.report.findings[:_SKILL_FINDINGS_SHOWN]:
                lines.append(
                    f"     - [{f.severity.value}] {f.rule} in {f.path or '(content)'}: {f.evidence[:80]}"  # noqa: E501
                )
                # The row above is the scanner's vocabulary and the real snippet; neither
                # tells a CLI user what the skill would be allowed to DO, which is the only
                # question a refusal leaves them. Indented under its row, and omitted rather
                # than echoing the rule name when this build has no sentence for it.
                gloss = rule_gloss(f.rule, getattr(f, "surface", ""))
                if gloss:
                    lines.append(f"       {gloss}")
            hidden = len(exc.report.findings) - _SKILL_FINDINGS_SHOWN
            if hidden > 0:
                # Without this the capped list reads as ALL the findings, on the one output
                # whose entire job is to justify the refusal. Same sentence the consent
                # surfaces render (`hiddenFindingsNote` in web/src/lib/scanFindings.ts).
                lines.append(f"     +{hidden} more finding{'' if hidden == 1 else 's'} not shown")
            _refuse(terminal_text(str("\n".join(lines))))
        except Exception as exc:
            _refuse(f"❌ Install failed: {terminal_text(str(exc))}")
        n = len(result.report.findings)
        note = f" (scanned, tier={result.tier.value}" + (f", {n} finding(s))" if n else ")")
        print(f"✅ Installed: {terminal_text(str(result.path))}{note}")
        return

    if cmd == "remove":
        name = args.name
        if not name or Path(name).name != name or name in (".", ".."):
            _refuse(f"❌ '{name}' is not a skill name")
        # The copy agents get (the loader's order, which the Skills list follows). Only the
        # home's own skills are PersonalClaw's to delete; one in the folder AI tools share is left
        # exactly where it is, and a folder that holds skills without being one is not a skill.
        found = SkillsLoader(install_builtins=False).skill_file(name)
        if found is not None and skills_dir() in found.parents:
            shutil.rmtree(found.parent)
            print(f"✅ Removed: {found.parent}")
            return
        if found is not None:
            _refuse(
                f"❌ Skill '{name}' is in {found.parent.parent}, outside PersonalClaw's home, so "
                "PersonalClaw does not delete it. Remove it there if you no longer want it."
            )
        _refuse(f"❌ Skill '{name}' not found")

    if cmd == "curate":
        from personalclaw.skills.curator import run_aging

        report = run_aging(dry_run=getattr(args, "dry_run", False))
        print(report.summary())
        for name in report.to_archived:
            print(f"  archived: {terminal_text(str(name))}")
        for name in report.to_stale:
            print(f"  stale:    {terminal_text(str(name))}")
        for name in report.reactivated:
            print(f"  active:   {terminal_text(str(name))}")
        return

    if cmd == "verify":
        from personalclaw.skills.loader import iter_skill_files
        from personalclaw.skills.marketplace import (
            EDITED,
            INTACT,
            TAMPERED,
            verify_skill_integrity,
        )

        installed = iter_skill_files(skills_dir())
        if not installed:
            print("No installed skills to verify.")
            return
        edited = damaged = 0
        marks = {INTACT: "✅", EDITED: "✎", TAMPERED: "⚠️"}
        for name, skill_md in installed:
            rep = verify_skill_integrity(skill_md.parent)
            # A skill with no record gets "·", not a check: there is nothing to compare it with,
            # and a green check would falsely imply "verified intact".
            summary = rep.summary().split(": ", 1)[1]
            print(f"  {marks.get(rep.state, '·')} " + terminal_text(f"{name}: {summary}"))
            for f in rep.mutated:
                print(f"       changed: {terminal_text(str(f))}")
            for f in rep.missing:
                print(f"       missing: {terminal_text(str(f))}")
            for f in rep.added:
                print(f"       added:   {terminal_text(str(f))}")
            edited += rep.state == EDITED
            damaged += rep.state == TAMPERED
        print(
            f"\n{len(installed)} skill(s) checked: {edited} edited since they were installed, "
            f"{damaged} with a damaged install record."
        )
        if damaged:
            sys.exit(1)


def _incident_cmd(args) -> None:  # noqa: ANN001
    """Dispatch ``personalclaw incident on|off|status`` (the kill switch).

    Operates on ``~/.personalclaw/incident.json`` directly — works with or without
    a running gateway; a live gateway picks up the change via the file's mtime
    within one poll interval. Interactive chat is never suspended.
    """
    from personalclaw.guardrails import incident as _inc

    action = getattr(args, "incident_action", None)
    if action == "on":
        try:
            st = _inc.activate(getattr(args, "reason", "") or "", by="cli")
        except _inc.IncidentReasonRequired as exc:
            print(str(exc), file=sys.stderr)
            sys.exit(1)
        print(
            "⛔ Incident mode ON — unattended work suspended.\n   reason: "
            f"{terminal_text(str(st.reason or '(none)'))}"
        )
        print("   Resume with: personalclaw incident off")
    elif action == "off":
        done = _inc.resume(by="cli")
        print("✓ Incident mode OFF — unattended work re-enabled.")
        if done.incident is not None:
            line = done.incident
            print(
                f"   recorded: {line['id']} · {line['started_at']} to {line['ended_at']}\n"
                f"   reason: {terminal_text(str(line['reason']))}"
            )
        if not done.recorded:
            print(f"   {terminal_text(done.why)}", file=sys.stderr)
    else:  # status (default)
        st = _inc.get_incident()
        if getattr(args, "as_json", False):
            # A state, not a check: exit 0 either way.
            print_json(
                {
                    "active": bool(st.active),
                    "started_at": st.started_at if st.active else None,
                    "reason": st.reason if st.active else None,
                }
            )
            return
        if st.active:
            print(
                f"⛔ Incident mode ACTIVE since {st.started_at}\n   reason: "
                f"{terminal_text(str(st.reason or '(none)'))}"
            )
        else:
            print("✓ No incident — automation running normally.")
