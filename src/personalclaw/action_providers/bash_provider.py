"""Bash hook provider — executes a shell command with templated env vars.

Runs ``/bin/sh -c <command>`` with ``PERSONALCLAW_HOOK_EVENT`` and
``PERSONALCLAW_HOOK_CONTEXT`` env vars, the structured event dict piped to
STDIN as JSON, process-group isolation, and timeout-driven SIGKILL. In the command,
``personalclaw`` is this install's own CLI (:func:`own_cli_function`). Each command is a run of
its own (``run_processes``): what it leaves running, a server that detached included, ends when
it exits.
"""

import asyncio
import json
import logging
import os
import re
import shlex
import time
from typing import TYPE_CHECKING, Any

from personalclaw import run_processes
from personalclaw.action_providers.base import (
    ActionContext,
    ActionProvider,
    ActionResult,
)
from personalclaw.cancellation import kill_timed_out, terminate_and_reap
from personalclaw.env import PROGRAM_RESOLUTION_NAMES, decides_what_runs

if TYPE_CHECKING:
    from personalclaw.shell_denylist import DeniedCommand

logger = logging.getLogger(__name__)

# The child environment is built by ALLOWLIST — `sandbox.build_child_env` — so a hook
# command like `env` or `printenv` cannot read the gateway's credentials at all. This
# replaced a name-pattern denylist: the denylist kept everything it did not
# recognise, which on a real gateway meant ~121 inherited variables minus the shapes the
# pattern happened to know, and it could never see a credential named in a shape nobody
# had thought of. The allowlist inverts the default.

_ENV_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


#: Env vars a PAYLOAD KEY may never set.
#:
#: 🔴 MEASURED. `_payload_env` merges AFTER the inherited environment (it used to be
#: `os.environ`; now the allowlisted base `sandbox.build_child_env` produces — the merge
#: ORDER, and so this hazard, is unchanged), so a payload key shadows the real variable.
#: Driven end to end: a payload of ``{"PATH": "<dir with a fake `date`>"}``
#: made the command ``date`` print ``HIJACKED``. The whole point of passing the payload as
#: ENV rather than string-templating the command is that a payload value cannot become
#: code — but a payload *key* could change which binary the code resolves to, which is the
#: same outcome by a different route.
#:
#: These are the variables that decide WHAT RUNS or WHERE IT LOOKS: the loader hijacks
#: (`LD_PRELOAD`, `DYLD_INSERT_LIBRARIES`), the resolution paths (`PATH`, `PYTHONPATH`),
#: the interpreter's own entry points (`BASH_ENV`, `PYTHONSTARTUP`), and the home/config
#: roots the harness itself reads back (`PERSONALCLAW_HOME`). A payload naming any of them
#: is either a mistake or an attack, and neither should win over the process environment.
#:
#: A DENYLIST rather than an allowlist here, deliberately and unlike the payload keys:
#: `$variables` are the trigger's documented user-facing surface (`$now`, `$job_id`,
#: `$last_result`, plus every key a kind's payload carries), so an allowlist would have to
#: enumerate them all and would silently drop a new kind's variables. The dangerous set,
#: by contrast, is small, well-known and stable. Its first part is
#: `env.PROGRAM_RESOLUTION_NAMES`, the names no stored secret is mirrored under either.
PROTECTED_ENV_NAMES: frozenset[str] = PROGRAM_RESOLUTION_NAMES | {
    # roots the harness reads back
    "HOME",
    "TMPDIR",
    "PERSONALCLAW_HOME",
    "PERSONALCLAW_WORKSPACE",
    "PERSONALCLAW_HOOK_EVENT",
    "PERSONALCLAW_HOOK_CONTEXT",
    # the run the command is, read back to end what it started
    run_processes.RUN_VARIABLE,
}


#: The variables programs read whatever the case of their name, matched in any case: a proxy (the
#: ``http_proxy`` family, by its ending) and npm's settings (``npm_config_…``, by its prefix).
_READ_IN_ANY_CASE_ENDINGS: tuple[str, ...] = ("_PROXY",)
_READ_IN_ANY_CASE_PREFIXES: tuple[str, ...] = ("NPM_CONFIG_",)

#: PersonalClaw's own names, which a workflow's step gives its command in capitals (``PC_CWD``,
#: ``PC_OPT_BUDGET_USD``): no program reads a ``PC_`` variable as its own. They come from the step
#: as its definition writes it (``workflows.engine.dispatch_action``: the node's ``payload``, bound
#: from the run's inputs and earlier steps), never from a fired event's payload, which starts a
#: run with the trigger's saved inputs only (``run_workflow_provider``).
_OWN_PREFIX = "PC_"


def _why_left_out(key: str) -> str:
    """Why the payload key *key* is not handed to the command as a variable, or ``""`` when it is.

    One rule over the whole name space. The variables programs read at start are named in
    capitals, and a trigger's payload keys are lowercase or camelCase, so a key reaches the command
    only when it holds a lowercase letter, or is one of PersonalClaw's own (:data:`_OWN_PREFIX`).
    Whatever its case, it never sets a variable that decides which code a program runs
    (:data:`PROTECTED_ENV_NAMES`, ``env.decides_what_runs``), nor one a program reads in lowercase
    too (a proxy, npm's settings), a ``PC_`` one included."""
    upper = key.upper()
    if key in PROTECTED_ENV_NAMES or decides_what_runs(key):
        return "it would set an environment variable that decides which code a program runs"
    if upper.endswith(_READ_IN_ANY_CASE_ENDINGS) or upper.startswith(_READ_IN_ANY_CASE_PREFIXES):
        return "it would set an environment variable a program reads whatever its case"
    if not upper.startswith(_OWN_PREFIX) and not any(char.islower() for char in key):
        return (
            "it is written in capitals, as the variables programs read at start are; a payload "
            "key that reaches the command holds a lowercase letter"
        )
    return ""


def _payload_env(ctx: ActionContext) -> dict[str, str]:
    """The trigger ``$variables`` (``$now``, ``$job_id``, ``$EVENT``…) as env
    vars, so a shell command resolves them natively. Env (not string-templating
    the command) on purpose: a payload value like ``last_result`` can hold
    arbitrary text — substituting it into the command line would be a shell
    injection vector. Keys that aren't valid shell identifiers are skipped.

    A key :func:`_why_left_out` names a reason for is skipped too, and that is the other half of
    the same defence: passing the payload as env stops a payload VALUE becoming code, and this
    stops a payload KEY changing which code runs. See ``PROTECTED_ENV_NAMES`` for the measurement.
    """
    out = {"EVENT": ctx.event, "CONTEXT": ctx.context}
    for k, v in (ctx.payload or {}).items():
        why = _why_left_out(k)
        if why:
            logger.warning("trigger payload key %r is left out: %s", k, why)
            continue
        if _ENV_NAME.match(k):
            out[k] = str(v)
    return out


#: A `$NAME` the command RUNS as a command, not one it hands to a program as data: the script of a
#: shell's `-c` (`sh -c "$CMD"`), what `eval` evaluates, or a word in command position (the start,
#: or after `;` `&` `|` `(` or a backtick). A workflow passes its check command in this way, so the
#: value never has to be quoted into the command line; `echo "$last_result"` stays data.
_RUN_VARIABLE = re.compile(
    r"""(?:\b(?:ba|z|da|k)?sh\s+(?:-\w+\s+)*-\w*c\w*\s+|\beval\s+|(?:^|[;&|(`])\s*)"""
    r"""["']?\$\{?([A-Za-z_][A-Za-z0-9_]*)"""
)


def _run_values(command: str, env: dict[str, str]) -> list[str]:
    """The payload values *command* runs as commands (:data:`_RUN_VARIABLE`), so they are
    screened as what will RUN, as the command itself is."""
    return [env[name] for name in _RUN_VARIABLE.findall(command) if env.get(name)]


#: The name a command runs this install's own PersonalClaw by (:func:`own_cli_function`).
OWN_CLI_NAME = "personalclaw"


def own_cli_function() -> str:
    """The shell function that makes ``personalclaw`` in a command run this install's own CLI.

    A command runs in ``/bin/sh`` on the gateway's ``PATH``, and in an isolated install nothing
    there is this install: a ``uv tool`` install (the documented default) keeps PersonalClaw in an
    environment of its own, so the ``python3`` on ``PATH`` has no PersonalClaw and a
    ``personalclaw`` there is another install's or none, and the desktop app is a frozen bundle
    with no interpreter and nothing on ``PATH``. So the command's shell is handed a function of that
    name first, running ``self_update.cli_argv`` (the one command every child that runs this
    install's CLI uses), and a step, hook or schedule that says ``personalclaw <command>`` runs the
    same install as the gateway that started it: alone, in a pipeline, a subshell or a
    substitution. A program the command starts (``env``, ``nohup``, ``xargs``, another
    ``sh -c``) looks the name up on ``PATH`` as it looks up any other, and
    ``command personalclaw`` asks ``PATH`` on purpose.

    Defined ahead of the command rather than written into it, so the text that is screened,
    audited and shown is the command as its author wrote it.
    """
    from personalclaw.self_update import cli_argv

    program = " ".join(shlex.quote(part) for part in cli_argv())
    return f'{OWN_CLI_NAME}() {{ {program} "$@"; }}\n'


def config_problem(config: dict[str, Any]) -> str:
    """Why a bash action's command could never run, asked when it is SAVED (the Triggers page and
    the chat's and the CLI's door alike); "" when it may. The shell denylist refuses its text, or
    it would delete the owner's home folder, the filesystem root or the folder it runs in
    (``protected_folders``), so every run would refuse it, and the owner would be asked to allow an
    automation that never runs. What a run is handed (a secret it names, a payload value it runs)
    is judged as it runs."""
    from personalclaw import protected_folders
    from personalclaw.shell_denylist import denied_command

    command = str((config or {}).get("command") or "").strip()
    denied = denied_command(command) if command else None
    if denied is not None:
        return f"Its command would never run: {denied.why()}."
    found = protected_folders.protected_delete(command, cwd=os.getcwd()) if command else None
    if found:
        return f"Its command would never run: {protected_folders.clause(found)}."
    return ""


def _refused(
    command: str, refused: "DeniedCommand | str", ctx: "ActionContext", *, control: str = ""
) -> ActionResult:
    """A refused bash action: audited with the control that refused it (the shell denylist's
    answer, or *control*'s sentence), and answered with the reason. Nothing ran, and a retry would
    be refused the same way, so it is the owner's to change (``failure_class="user"``)."""
    from personalclaw.command_audit import audit_command_refusal
    from personalclaw.shell_denylist import DeniedCommand

    audit_command_refusal(
        command,
        refused,
        source="action_provider",
        operation="bash_action",
        control=control,
        metadata={"provider": "bash", "event": getattr(ctx, "event", "")},
    )
    reason = refused.refusal() if isinstance(refused, DeniedCommand) else refused
    return ActionResult(success=False, error=reason, failure_class="user")


class BashActionProvider(ActionProvider):
    @property
    def name(self) -> str:
        return "bash"

    @property
    def display_name(self) -> str:
        return "Bash Command"

    @property
    def supports_blocking(self) -> bool:
        return True  # PreToolUse exit-code-2 contract

    async def execute(
        self,
        action_config: dict[str, Any],
        ctx: ActionContext,
        timeout: int = 30,
    ) -> ActionResult:
        command = (action_config.get("command") or "").strip()
        if not command:
            return ActionResult(success=False, error="Bash hook is missing 'command' field")

        # 🔴 Screen the command the way the INTERACTIVE path does. This provider runs
        # `/bin/sh -c <command>` straight from `action_config`, and nothing on the way in
        # screened it: `hooks.py` and the native bash tool both call
        # `security.is_sensitive_bash_command`, but an ACTION never reached either. So a bash
        # action could read `~/.ssh/id_rsa` where the same command typed at the agent is refused.
        #
        # The import path is why this matters beyond the API: `snapshot._merge_crons` appends an
        # imported job VERBATIM, so restoring an archive installed whatever bash action it carried.
        # Screening here rather than at import covers every creator — import, the HTTP API, the UI,
        # another app — instead of the one that happened to be noticed.
        #
        # Refused, not sanitised: there is no safe rewrite of a command that names a credential.
        # A relative path is read from where the command runs: the folder its dispatch set
        # (`ActionContext.cwd`, a lifecycle hook's chat folder), or else the gateway's own.
        #
        # Then the shell denylist every command path asks (`shell_denylist.denied_command`), here
        # whoever started the action: a schedule, a hook, Run now, a webhook, a workflow node, an
        # approved proposal. And a delete of the owner's home folder, the filesystem root or the
        # folder it runs in (`protected_folders`), which always needs a person's yes and has
        # nobody here to give it. All judge what will RUN: the command, and a payload value it
        # runs as a command (`_run_values`).
        from personalclaw import protected_folders, security, shell_denylist

        payload_env = _payload_env(ctx)
        where = str(getattr(ctx, "cwd", "") or "")
        for text in (command, *_run_values(command, payload_env)):
            refusal = security.is_sensitive_bash_command(text, cwd=where or os.getcwd())
            if refusal:
                return _refused(command, refusal, ctx, control="sensitive_path")
            if (denied := shell_denylist.denied_command(text)) is not None:
                return _refused(command, denied, ctx)
            if found := protected_folders.protected_delete(text, cwd=where or os.getcwd()):
                said = protected_folders.refusal(found, where="a bash action")
                return _refused(command, said, ctx, control="protected_folder")

        # 🔴 The action's OWN bound wins over the caller's default, matching `run-script`
        # (which has always read `action_config["timeout"]` and preferred it). Measured on the
        # store-backed fire path: a migrated command cron carries `{"command": ..., "timeout": 600}`
        # in its action config — losslessly, the migration keeps it — but `_fire_store_trigger`
        # calls `execute(config, ctx)` with no `timeout=`, so this took the 30s SIGNATURE DEFAULT
        # and killed at 30s what the legacy dispatcher allowed 600s. Driven both ways: a
        # `sleep 3` under `{"timeout": 1}` ran the full 3s (the user's bound ignored), and the
        # 600s allowance a user configured was silently cut to 30.
        try:
            configured = int(action_config.get("timeout", 0) or 0)
        except (ValueError, TypeError):
            configured = 0
        timeout = configured or timeout

        from personalclaw.sandbox import (
            PROFILE_TOOL,
            SandboxEnforcementUnavailable,
            build_child_env,
            create_subprocess_limited,
            no_network_note,
            open_file_limit_words,
            wrap_argv,
        )

        start = time.monotonic()
        # The allowlisted base, plus the values this site COMPUTES (never inherits): the
        # trigger's `$variables`, the hook event/context the contract promises and the command's
        # run marker. The payload keys have already passed `PROTECTED_ENV_NAMES`, so a payload
        # cannot shadow PATH or a loader variable; `build_child_env` applies the credential floor
        # to these too, so it cannot set an AWS session either.
        run = run_processes.own()
        env = build_child_env(
            site="bash-action",
            extra={
                **payload_env,
                "PERSONALCLAW_HOOK_EVENT": ctx.event,
                "PERSONALCLAW_HOOK_CONTEXT": ctx.context,
                run_processes.RUN_VARIABLE: run.mark,
            },
        )
        argv = ["/bin/sh", "-c", own_cli_function() + command]
        try:
            # Held to the egress tier of the run the action is dispatched for, which the
            # dispatch binds (`net.policy.egress_held_to`): with none, it runs with no network.
            wrapped_argv, cleanup_path = wrap_argv(argv)
        except SandboxEnforcementUnavailable as exc:
            # Refused, and never run outside the sandbox or with a network its run does not give
            # it. Not `blocked`: that is a hook's own answer (exit 2), and this command never ran
            # to give one.
            return _refused(command, str(exc), ctx, control="sandbox")

        proc = None
        try:
            # Resource ceiling: a hook/cron bash command is agent-influenced —
            # deliver the ``tool`` ceiling (full caps + OOM bias) via the post-exec shim.
            proc = await create_subprocess_limited(
                *wrapped_argv,
                profile=PROFILE_TOOL,
                cwd=where or None,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=env,
                start_new_session=True,
            )
            stdout_b, stderr_b = await asyncio.wait_for(
                proc.communicate(input=json.dumps(ctx.payload).encode()),
                timeout=timeout,
            )
            elapsed = int((time.monotonic() - start) * 1000)
            exit_code = proc.returncode or 0
            stderr = stderr_b.decode(errors="replace").strip()
            # A command that failed with its network taken away says only that it could not
            # connect; its run's record says why. An exit 2 is a hook's own answer, in its words.
            if exit_code not in (0, 2) and (note := no_network_note()):
                stderr = f"{stderr}\n{note}" if stderr else note
            if exit_code not in (0, 2) and (
                limit := open_file_limit_words(stderr, child="a hook's command")
            ):
                stderr = f"{stderr}\n{limit}"
            return ActionResult(
                success=exit_code == 0,
                exit_code=exit_code,
                stdout=stdout_b.decode(errors="replace").strip(),
                stderr=stderr,
                duration_ms=elapsed,
                blocked=exit_code == 2,
            )
        except asyncio.TimeoutError:
            # kill_timed_out is the ONE owner of this path. It replaced a hand-rolled
            # `os.killpg(proc.pid, SIGKILL)` followed by an UNBOUNDED
            # `await proc.communicate()`. Two things the owner does that the copy did
            # not: it CHECKS group leadership before signalling a group (a bare killpg
            # on a child that is not its own leader signals the gateway itself), and its
            # reap is bounded — an unbounded drain hands the command its own runtime
            # back whenever a grandchild survives the signal, wearing the timeout's name.
            if proc is not None:
                await kill_timed_out(proc)
            return ActionResult(
                success=False,
                error=f"Timed out after {timeout}s",
                duration_ms=int((time.monotonic() - start) * 1000),
            )
        except asyncio.CancelledError:
            # Cancelled while it runs (its workflow run was stopped, the gateway is stopping): the
            # command is not the task's to abandon, so it is ended and collected first.
            if proc is not None:
                await terminate_and_reap(proc)
            raise
        except Exception as exc:
            return ActionResult(
                success=False,
                error=str(exc),
                duration_ms=int((time.monotonic() - start) * 1000),
            )
        finally:
            if cleanup_path:
                try:
                    os.unlink(cleanup_path)
                except OSError:
                    pass
            if proc is not None:
                await run.ended(proc.pid)


def create_provider(config: dict[str, Any] | None = None) -> "BashActionProvider":
    return BashActionProvider()
