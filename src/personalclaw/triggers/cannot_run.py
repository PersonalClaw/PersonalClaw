"""An automation that cannot run its action: why, in its owner's words, and what is kept of it.

A fire can reach its dispatch and find nothing it can run: no app running here provides its action,
a ``{{secret:…}}`` its action uses does not resolve (`triggers.secrets`), or the trigger names no
action at all. Both dispatches refuse it before anything runs — `gateway._fire_store_trigger` for a
fire (clock, event, file, web watch, chained, a webhook's request, a view's render, a run an agent,
an app or a program asked for) and `dashboard.handlers.trigger_runs._dispatch_store_action` for a
run of yours (Run now, an answer, the restart review's Run now) — and :func:`refuse` keeps the
refusal where its owner looks, as the other refusals on those paths are kept. It used to be a
warning in the log and a bare return: the automation looked healthy on the Triggers page and never
ran.

* Its row in the run history reads ``refused``, saying why (`run_record.record_refusal`).
* Its last run, which the Triggers page shows, is that refusal, with the same sentence.
* Its owner hears of it once, on the automation's failure route (`delivery.report_run`: the Inbox,
  unless they routed its failures elsewhere). A refusal for the same reason at a later fire is
  recorded and says nothing new, so nothing more is sent until a run gets through or a run is
  refused for another reason (a changed action, a different secret).

Each sentence names what is missing — the app and its action, or the secret by its name — and never
a value, then what to do. It does not say that the run did not happen: every surface that shows it
does (the history's `refused`, the notice's "<name> did not run", the chat's "did not run:").

An action that starts a workflow is refused the same way while the workflow engine is switched off
or isn't running (:func:`engine_refusal`). As a failed run it would count toward the pause, and the
automation would stay paused once the engine is there again.

The app is known when it registered the action in this process
(`action_providers.registry.action_origin`), which an enable does; for an action no app registered
here (a gateway started since the app went, or one whose apps have not started) the sentence says
what is true then: no app running here provides it.
"""

from __future__ import annotations

import logging
from typing import Any

logger = logging.getLogger(__name__)

#: Why a trigger that names no action did not run.
NO_ACTION = "It has no action. Choose what it runs on the Triggers page, or delete it."

#: Why no workflow starts while the engine is switched on and isn't there: PersonalClaw started
#: while it was off.
NO_ENGINE = "The workflow engine isn't running, so this can't start. Restart PersonalClaw."

#: The actions that start a run on the workflow engine: Run workflow, and the Self-QA watch, which
#: starts one for the new commits it finds.
_STARTS_A_WORKFLOW = frozenset({"run-workflow", "selfqa-commit-watch"})


def engine_refusal(provider: str) -> str:
    """Why a run whose action *provider* starts a workflow can't start one now, or ``""`` when it
    can and for every other action: the workflow engine is switched off
    (`workflows.settings.why_no_run_starts`), or it isn't running.

    Asked before the action runs, so nothing it does on the way to its start is done either."""
    if provider not in _STARTS_A_WORKFLOW:
        return ""
    from personalclaw.action_providers.services import get_action_services
    from personalclaw.workflows.settings import why_no_run_starts

    services = get_action_services()
    engine = getattr(services, "workflows", None)
    if off := why_no_run_starts(engine):
        return off
    return NO_ENGINE if services is not None and engine is None else ""


def before_its_action(provider: str) -> str:
    """Why a run can't go on before its action *provider* is even looked up, or ``""``: its trigger
    names none, or it starts a workflow and the workflow engine takes none now."""
    return engine_refusal(provider) if provider else NO_ACTION


def missing_action(provider: str) -> str:
    """Why a run whose action *provider* nothing here provides did not run.

    Names the app the action came from and what became of it — removed, failed to start, switched
    off, or running without that action — when the app registered it in this process; otherwise
    that no app running here provides it, which is true whatever the reason. Never raises: a lookup
    that fails says the second.
    """
    try:
        sentence = _from_its_app(provider)
    except Exception:  # noqa: BLE001 - the sentence that is always true stands in
        logger.debug("could not look up the app of action %r", provider, exc_info=True)
        sentence = ""
    return sentence or (
        f"No app running here provides its “{provider}” action. Install or activate the app that "
        "provides it, or change what it runs."
    )


def _from_its_app(provider: str) -> str:
    """The sentence naming the app that registered *provider* in this process, or ""."""
    from personalclaw.action_providers.registry import action_origin
    from personalclaw.providers.registry import get_provider_registry

    origin = action_origin(provider)
    if origin is None:
        return ""
    registry = get_provider_registry()
    primary = registry.get(origin.app)
    if primary is None:
        return (
            f"The “{origin.app_label}” app that provides its “{origin.label}” action is not "
            "installed. Install it again from the Store, or change what it runs."
        )
    records = [r for r in registry.list_for_app(origin.app) if r.provider_config.type == "action"]
    records = records or [primary]
    app = f"The “{primary.manifest.displayName or origin.app_label}” app"
    action = f"its “{origin.label}” action"
    if any(r.error for r in records):
        return (
            f"{app} that provides {action} did not start, and Settings → Models & Providers → "
            "Providers says why. Fix the app, or change what it runs."
        )
    if not any(r.enabled for r in records):
        return (
            f"{app} that provides {action} is deactivated. Activate it in Apps, or change what "
            "it runs."
        )
    return f"{app} no longer provides {action}. Change what it runs on the Triggers page."


def missing_secret(missing: Any) -> str:
    """Why a run whose action uses a secret that does not resolve did not run: the secret by its
    name (`triggers.secrets.UnresolvedSecret.key`), never a value, and for a key PersonalClaw keeps
    for a setting of its own, why no action can read it. An action refused for where its config
    names a secret (``triggers.secrets.ActionRefused``) says so in its own words."""
    if said := str(getattr(missing, "said", "") or ""):
        return f"Its action can't run: {said}."
    key = str(getattr(missing, "key", "") or "")
    refused = getattr(missing, "refused", None)
    if refused is not None:
        return (
            f"Its action uses the secret “{key}”, but {getattr(refused, 'cause', '')}. To use a "
            f"secret here, {getattr(refused, 'remedy', '')}."
        )
    return (
        f"Its action uses the secret “{key}”, which could not be found in Settings → Secrets. "
        "Add it there, or take it out of the action."
    )


async def refuse(
    trigger: Any,
    why: str,
    *,
    source: str,
    state: Any = None,
    store: Any = None,
    runs: Any = None,
) -> str:
    """Refuse a run of *trigger* that has nothing it can run, saying *why*. Returns the id of the
    row that records it (``""`` when none could be written).

    Records the refused run and its stamps (`run_record.record_refusal`; *source* what started the
    run, `triggers.run_source`, and *store* and *runs* the home's stores to write) and, the first
    time *trigger* is refused for *why*, tells its owner on its failure route through *state*.
    Never raises: the run was refused whatever becomes of its record.
    """
    from personalclaw.triggers import delivery, run_record

    trigger_id = str(getattr(trigger, "id", "") or "")
    logger.warning("trigger %s not run: %s", trigger_id, why)
    run_id, news = await run_record.record_refusal(
        trigger, why=why, source=source, store=store, runs=runs
    )
    if not news:
        return run_id
    name = str(getattr(trigger, "name", "") or "") or trigger_id or "An automation"
    delivery.report_run(state, trigger, ok=False, error=why, title=f"{name} did not run")
    return run_id
