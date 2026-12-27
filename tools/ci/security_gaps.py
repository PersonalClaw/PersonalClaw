"""The security-marked deep test modules whose import closure has a gap, and the ways off the list.

A security-marked deep module runs on any change its import closure reaches
(``tools/ci/tier.py``), so the closure has to be complete. One that starts a child the import
graph cannot follow (a nested pytest, a Python or PersonalClaw child, a command built at run time)
has a gap, and is quick, unless it also does what only a deep module may. Then it is listed in
:data:`GAPS`, with why, and runs on every pull request's and queue run as its own job, and in every
deep run whose change touches ``src/`` or ``tests/``.

The list only shrinks. A module leaves it when it is rewritten to fit the quick tier, or when
:data:`REACHES` names the paths its children run, so a deep run selects it for a change to them.
``tests/rails/test_every_test_module_names_its_tier_tree.py`` holds both lists to the tree: an
entry whose module is gone, or no longer has a gap, fails, and so does a gap no list names.

Standard library only, like every file in ``tools/ci``; this module imports nothing, so
``tools/ci/shards.py`` and ``tools/ci/tier.py`` can both read it.
"""

from __future__ import annotations

#: Each listed module, by repository path, with its gap and what keeps it from the quick tier.
GAPS: dict[str, str] = {
    "tests/test_a_sandboxed_tool_server_reaches_its_restarted_gateway_or_says_why.py": (
        "starts sys.executable and a command it builds; a 130 s timeout"
    ),
    "tests/test_browse_cdp_live.py": "starts a browser it finds at run time; a 130 s timeout",
    "tests/test_ci_jobs.py": "a helper starts sys.executable; a test asserts on a deadline",
    "tests/test_ci_jobs_replay.py": "starts a nested pytest",
    "tests/test_ci_jobs_rerun.py": "starts a nested pytest; tests assert on a job's time",
    "tests/test_dev_tools_act_only_on_a_named_scratch_home.py": (
        "starts a command it builds; a 50 s timeout"
    ),
    "tests/test_each_agent_cli_starts_under_the_sandbox_profile.py": (
        "starts an agent CLI it finds at run time"
    ),
    "tests/test_import_scan_answers_before_reading_a_long_history.py": (
        "starts sys.executable; a 60 s timeout"
    ),
    "tests/test_importing_personalclaw_touches_no_home.py": "starts sys.executable; a 40 s timeout",
    "tests/test_no_test_git_reaches_the_machines_credential_helper.py": "starts a nested pytest",
    "tests/test_quarantine.py": "starts a nested pytest; a 60 s timeout",
    "tests/test_real_home_guard.py": "starts a nested pytest",
    "tests/test_shell_syntax_splits_a_line_as_bash_does.py": (
        "starts a shell it finds at run time; a 100 s timeout"
    ),
    "tests/test_yolo_answers_a_pull_from_the_repos_own_remote.py": (
        "a helper starts a command it builds; a test asserts on a duration"
    ),
}

#: A security-marked deep module whose children's code is named here instead: each repository
#: path prefix a child it starts runs. A change under one selects it for a deep run.
REACHES: dict[str, tuple[str, ...]] = {
    # Its runner, in a child of its own so a test can signal it as a terminal would, runs run.py.
    "tests/test_ci_run_stops_real_process_groups.py": ("tools/ci/run.py",),
    # Its child runs the push rule on a 1 MB line, the denylist's push pattern put back.
    "tests/test_the_push_rule_reads_a_long_line_within_its_cpu_bar.py": (
        "src/personalclaw/security.py",
        "src/personalclaw/shell_denylist.py",
    ),
}


#: Each module under ``src/`` that starts a child the import graph does not follow, with the
#: package's own modules the child runs: none when it runs no PersonalClaw code (git, ffmpeg, the
#: installer, an editor, an agent CLI, an app's own hook). A security test whose closure reaches
#: the spawner holds those modules as if the spawner imported them, so a change to one selects it.
#: The tier rail fails on a ``src/`` module that starts such a child and is not here, on an entry
#: that no longer does, and on a module ``_frozen_child.CHILD_MODULES`` declares that no entry runs.
SRC_CHILDREN: dict[str, tuple[str, ...]] = {
    "src/personalclaw/_launch_lock.py": (),  # execs the command it fronts
    "src/personalclaw/_spawn_exec_shim.py": (),  # execs the command it fronts
    "src/personalclaw/acp/cli_resolve.py": (),  # npm and node
    "src/personalclaw/agents/runners.py": (),  # an agent CLI the catalog names
    "src/personalclaw/apps/app_manager.py": (),  # an app's own setup hook
    "src/personalclaw/apps/app_python.py": (),  # pip, installing an app's packages
    "src/personalclaw/apps/backend_runtime.py": (
        "personalclaw._app_python_child",
        "personalclaw._spawn_exec_shim",
        "personalclaw.sdk",
    ),
    "src/personalclaw/apps/quality.py": ("personalclaw.sdk",),  # pytest over an app's tests
    "src/personalclaw/apps/worker_runtime.py": (
        "personalclaw._app_python_child",
        "personalclaw._spawn_exec_shim",
        "personalclaw.sdk",
    ),
    "src/personalclaw/checkout_update.py": (),  # the installer
    "src/personalclaw/cli_config.py": (),  # the owner's editor
    "src/personalclaw/cli_doctor.py": (),  # interpreter and pip probes
    "src/personalclaw/cli_run.py": ("personalclaw.__main__",),  # the gateway, through the CLI
    "src/personalclaw/cli_server.py": ("personalclaw.__main__",),  # the gateway; tail; installer
    "src/personalclaw/computer_use/macos_tcc.py": (),  # macOS's log
    "src/personalclaw/configured_remote.py": (),  # git
    "src/personalclaw/dashboard/handlers/files.py": (),  # git and ripgrep
    "src/personalclaw/dashboard/handlers/updates.py": (),  # git and the installer
    "src/personalclaw/durability/state_history.py": (),  # git
    "src/personalclaw/evals/runner.py": ("personalclaw.evals.child",),
    "src/personalclaw/gateway.py": (),  # the installer, repairing a dependency
    "src/personalclaw/knowledge/pipeline/nodes/media_nodes.py": (),  # ffmpeg and ffprobe
    # Its own harness text, which it writes and runs, and the pack's own code.
    "src/personalclaw/knowledge_providers/pack_parse.py": ("personalclaw._spawn_exec_shim",),
    "src/personalclaw/local_models/sidecar.py": (
        "personalclaw.local_models._sidecar_child",
        "personalclaw._spawn_exec_shim",
    ),
    "src/personalclaw/loop/worktree.py": ("personalclaw._spawn_exec_shim",),  # git, shimmed
    "src/personalclaw/net/git.py": (),  # git
    "src/personalclaw/process_facts.py": (),  # process listings
    "src/personalclaw/providers/availability.py": ("personalclaw.__main__",),  # the CLI's probe
    "src/personalclaw/restart_request.py": ("personalclaw.__main__",),  # the gateway's restart
    "src/personalclaw/sandbox.py": (
        "personalclaw._launch_lock",
        "personalclaw._namespace_probe",
        "personalclaw._spawn_exec_shim",
    ),
    # Its own launcher text, which runs the owner's script function, under the shim.
    "src/personalclaw/schedule_script.py": ("personalclaw._spawn_exec_shim",),
    "src/personalclaw/self_update.py": (),  # git and the installer
    "src/personalclaw/selfqa/evidence.py": (),  # ffmpeg and ffprobe
    "src/personalclaw/selfqa/fix_branch.py": ("personalclaw._spawn_exec_shim",),  # git, shimmed
    "src/personalclaw/selfqa/triage.py": (),  # git
    "src/personalclaw/selfqa/watch.py": (),  # git
    "src/personalclaw/tmux_substrate.py": (),  # tmux
    "src/personalclaw/transcribe.py": (),  # ffmpeg and the speech engine
    "src/personalclaw/triggers/liveness.py": (),  # git
    "src/personalclaw/turn_claims.py": (),  # git
    "src/personalclaw/uploads/content_scan.py": ("personalclaw.uploads.scan_child",),
    "src/personalclaw/voice_reply.py": (),  # ffmpeg
    "src/personalclaw/workflows/review_service.py": (),  # git
}

#: Modules that start a PersonalClaw child through another module's call (a spawn seam, an
#: argv an agent runtime runs), so no call of their own shows it: each with the modules it runs.
SRC_CHILDREN_BY_SEAM: dict[str, tuple[str, ...]] = {
    "src/personalclaw/computer_use/service.py": ("personalclaw.computer_use.driver_host",),
    "src/personalclaw/agent.py": ("personalclaw.__main__",),  # the CLI's mcp-core server
}
