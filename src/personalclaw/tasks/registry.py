"""Task provider registry — aggregates tasks across all registered backends.

Every door that writes a task comes through the writes below, whichever provider holds it, so they
are where the work of an Incognito or Temporary chat is refused a task or a comment: either is kept
after the chat and read by your other chats and loops (``lasting_work``). Reading, and deleting a
task or a comment, are unchanged.
"""

import asyncio
import logging
import time
from typing import Any

from personalclaw import lasting_work
from personalclaw.tasks import reconcile
from personalclaw.tasks.models import Task, TaskComment, TaskPriority
from personalclaw.tasks.provider import TaskProvider

logger = logging.getLogger(__name__)

_providers: dict[str, TaskProvider] = {}

#: The widest page any single caller may take, and the width each provider is asked for.
#: One number because the HTTP route and the agent's ``task_list`` tool are two doors onto
#: this same aggregation: a page cap they each picked separately is how ``limit`` came to
#: mean two different things on the two surfaces (#2984).
MAX_TASK_PAGE = 500


class UnknownTaskProvider(ValueError):
    """A ``provider`` name this registry does not recognize.

    A ``ValueError`` subclass so the write paths' existing ``except ValueError`` handling
    still catches it, and its own type so a handler can answer 400 *naming the provider*
    rather than matching prose.
    """


def _announce() -> None:
    """Tell every open dashboard the task list changed: the gateway's `tasks` refresh hint.

    Sent here, by the five writes below, because every door that writes a task comes through them
    (the Tasks page, the agent's `task_update`, a loop finishing its task, a workflow step, a bulk
    edit, the phone) whichever provider holds it. The surfaces that list tasks (the phone
    companion's Tasks lane, Home's ready list) re-read on the hint, and nothing sent one, so a task
    finished at one of those doors stayed open on every page left open until a reload. A write
    that found nothing to change says nothing. Best-effort, and a no-op headless.
    """
    try:
        from personalclaw.inbox_providers.native_source import get_dashboard_state

        state = get_dashboard_state()
        if state is not None:
            state.push_refresh("tasks")
    except Exception:
        logger.debug("tasks: could not announce a change", exc_info=True)


def register_provider(provider: TaskProvider) -> None:
    _providers[provider.name] = provider


def unregister_provider(name: str) -> None:
    _providers.pop(name, None)


def get_provider(name: str) -> TaskProvider | None:
    return _providers.get(name)


def list_providers() -> list[str]:
    return list(_providers.keys())


def _ensure_native() -> None:
    if "native" not in _providers:
        from personalclaw.tasks.native import NativeTaskProvider

        register_provider(NativeTaskProvider())


def _resolve(name: str | None) -> TaskProvider | None:
    """One provider name → the provider it addresses, or ``None`` meaning "every provider".

    This function exists because the same ``if name and name in _providers … else <all
    providers>`` shape was written out in seven places, and it conflated two inputs that
    are not alike: **no provider given** (legitimately "search them all") and **a name I
    do not recognize** (only ever a client error). Reading the second as the first meant a
    scoped call silently acted on a record it had not addressed — ``DELETE
    /api/tasks/{id}?provider=jira`` deleted the *native* task and answered ``{"ok": true}``
    (#2983). ``create_task`` was the one door that raised on an unknown name; this is that
    behavior, once, for all eight.

    The sibling artifacts registry already resolves the same pluggable-provider design this
    way (``_providers.get(name or "native")`` → a handler refusal), so the shape is being
    made consistent rather than invented.
    """
    _ensure_native()
    if not name:
        return None
    prov = _providers.get(name)
    if prov is None:
        raise UnknownTaskProvider(f"Unknown task provider: {name}")
    return prov


def _resolve_one(name: str | None) -> TaskProvider:
    """The single provider a call that must name exactly one addresses; falsy → native.

    ``create_task`` cannot mean "all providers", so an absent or empty name is the DEFAULT
    provider here rather than a wildcard — the one place the two readings differ.
    """
    _ensure_native()
    prov = _providers.get(name or "native")
    if prov is None:
        raise UnknownTaskProvider(f"Unknown task provider: {name}")
    return prov


async def _routed(task_id: str, provider_name: str | None) -> TaskProvider | None:
    """The provider a by-id call addresses: the one NAMED, or whichever holds the id.

    Raises :class:`UnknownTaskProvider` for a name that is not registered. The
    holder search is what "no name given" *means*; it is never what an unrecognized
    name degrades to — with two providers registered that fallback would let
    ``?provider=A`` mutate a task owned by B.
    """
    prov = _resolve(provider_name)
    if prov is not None:
        return prov
    for candidate in list(_providers.values()):
        if await candidate.get_task(task_id):
            return candidate
    return None


def _page(limit: int, offset: int) -> tuple[int, int]:
    """A slice window that cannot address the far end of the list.

    ``all_tasks[offset : offset + limit]`` with ``limit=-1`` is ``[0:-1]`` — a silently
    SHORT page, returned 200 beside a ``total`` computed before the slice, so the response
    advertised 6 while carrying 5 (#2984). With ``offset=-2`` it is ``[-2:0]``, an empty
    page. Floors only, no ceiling: the page cap belongs to the surface that serves a page,
    and the internal projections (``ready_tasks``, ``search_tasks``) legitimately ask for
    the whole corpus through here.
    """
    return max(1, int(limit)), max(0, int(offset))


#: How many rows one provider request asks for while a collection is being assembled.
#: Providers are paged until exhausted, so this is a request-size knob — not a ceiling on
#: what comes back.
_PROVIDER_PAGE = 500

#: Ceiling on how many rows ONE provider may contribute to a collection. It does two jobs:
#: it bounds memory against a provider with an enormous backlog, and it is the TERMINATION
#: guarantee for the paging loop — a provider that ignored ``offset`` would otherwise
#: re-serve its first page forever. Hitting it is REPORTED (``truncated``), never absorbed:
#: a window presented as the whole truth is the defect this seam exists to prevent.
MAX_ROWS_PER_PROVIDER = 10_000


async def _collect_from(
    prov: TaskProvider,
    *,
    status: str | None,
    assignee: str | None,
    project: str | None,
) -> tuple[list[Task], bool]:
    """Every row one provider will give us for these filters, and whether the bound cut it off."""
    collected: list[Task] = []
    while True:
        # Ask only for what the bound still allows, so `MAX_ROWS_PER_PROVIDER` is an exact row
        # ceiling rather than a page-granular one — a fixed page size would overshoot it by up
        # to a page, and could not be enforced at all below one page.
        want = min(_PROVIDER_PAGE, MAX_ROWS_PER_PROVIDER - len(collected))
        if want <= 0:
            logger.warning(
                "Task provider %s holds more than %d rows; this collection is a window, not the "
                "whole set",
                prov.name,
                MAX_ROWS_PER_PROVIDER,
            )
            return collected, True
        page, provider_total = await prov.list_tasks(
            status=status,
            assignee=assignee,
            project=project,
            limit=want,
            offset=len(collected),
        )
        if not page:
            # Nothing more is served, whatever the count claimed. Truncated only when the
            # provider's own `total` says rows exist that it will not hand over.
            return collected, len(collected) < provider_total
        collected.extend(page)
        # Exhausted, per the provider's own count — which is the ONLY sound stop condition. A
        # SHORT page is not one: a provider is free to clamp `limit` to its own maximum page size,
        # and reading that as "out of rows" is exactly the silent truncation this seam exists to
        # remove. Checked before looping, so a provider holding exactly `MAX_ROWS_PER_PROVIDER`
        # rows is complete rather than reported as truncated.
        if len(collected) >= provider_total:
            return collected, False


async def collect_tasks(
    status: str | None = None,
    assignee: str | None = None,
    project: str | None = None,
    task_list_id: str | None = None,
    provider_filter: str | None = None,
    owner: str = "",
) -> tuple[list[Task], bool]:
    """EVERY task matching the filters, from every provider, newest-updated first.

    Returns ``(tasks, truncated)``. ``truncated`` is True when a provider held more rows
    than :data:`MAX_ROWS_PER_PROVIDER`, i.e. the result is a window rather than the whole
    match, and the caller owes its reader that fact.

    This primitive exists because the aggregate has to be COMPLETE to be *correct*, not
    merely long. Dependency edges, ``block_reason`` and "what depends on this" are all
    derived by looking a prerequisite up in the set at hand, so a task whose prerequisite
    fell outside the window reads as having **no prerequisite at all** — a clean unblocked
    node rather than a missing one. Callers used to spell this ``limit=10_000``, which is
    the same window wearing a number that looks like a promise.
    """
    _ensure_native()
    all_tasks: list[Task] = []
    truncated = False
    # `_resolve`, not an `in _providers` test: an UNRECOGNIZED provider name must raise
    # rather than degrade to "every provider" (#2983), and that refusal is the one this
    # module already makes at its seven other doors.
    named = _resolve(provider_filter)
    sources = [named] if named is not None else list(_providers.values())
    for prov in sources:
        try:
            tasks, cut = await _collect_from(
                prov, status=status, assignee=assignee, project=project
            )
            all_tasks.extend(tasks)
            truncated = truncated or cut
        except Exception:
            logger.warning("Task provider %s failed to list", prov.name, exc_info=True)

    if task_list_id:
        all_tasks = [t for t in all_tasks if t.task_list_id == task_list_id]
    if owner:
        # The `mine=1` lens. Applied HERE, beside the other post-aggregation filters, so it
        # composes with paging: filtering a window instead would shrink pages after the slice
        # and make `total` describe one page.
        all_tasks = [t for t in all_tasks if t.belongs_to(owner)]
    all_tasks.sort(key=lambda t: t.updated_at or t.created_at, reverse=True)
    return all_tasks, truncated


async def own_tasks(project: str) -> list[Task]:
    """The tasks of *project* in our own store. An error arrives here, where :func:`collect_tasks`
    passes over a provider that can't be read: whoever deletes the project has to know."""
    tasks, _ = await _collect_from(
        _resolve_one("native"), status=None, assignee=None, project=project
    )
    return tasks


async def list_all_tasks(
    status: str | None = None,
    assignee: str | None = None,
    project: str | None = None,
    task_list_id: str | None = None,
    provider_filter: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> tuple[list[Task], int]:
    """One WINDOW of :func:`collect_tasks`, plus the size of the whole matching set.

    For callers that genuinely serve a window (an agent tool's ``limit``). Anything that
    derives a dependency fact — an edge, a block reason, a dependents list — wants
    ``collect_tasks`` instead; see its docstring for why a window gets those wrong.
    """
    # Clamped before slicing: `[offset : offset + limit]` with `limit=-1` is `[0:-1]`, a
    # silently SHORT page served 200 beside a `total` computed before the slice (#2984).
    limit, offset = _page(limit, offset)
    tasks, _ = await collect_tasks(
        status=status,
        assignee=assignee,
        project=project,
        task_list_id=task_list_id,
        provider_filter=provider_filter,
    )
    return tasks[offset : offset + limit], len(tasks)


async def get_task(task_id: str, provider_name: str | None = None) -> Task | None:
    """Get a single task. If provider_name is given, query only that provider."""
    prov = await _routed(task_id, provider_name)
    return await prov.get_task(task_id) if prov is not None else None


async def create_task(provider_name: str = "native", **fields: Any) -> Task:
    lasting_work.refuse(lasting_work.TASKS, lasting_work.CREATE)
    prov = _resolve_one(provider_name)
    if prov.readonly:
        raise ValueError(f"Provider '{prov.name}' is read-only")
    task = await prov.create_task(**fields)
    _announce()
    return task


async def update_task(
    task_id: str,
    provider_name: str | None = None,
    *,
    base_revision: str | None = None,
    **fields: Any,
) -> Task | None:
    """Apply ``fields`` to the task. ``base_revision`` is a whole-form save's precondition — see
    :meth:`TaskProvider.update_task`; every server-side writer omits it."""
    lasting_work.refuse(lasting_work.TASKS, lasting_work.CHANGE)
    prov = await _routed(task_id, provider_name)
    if prov is None:
        return None
    if prov.readonly:
        raise ValueError(f"Provider '{prov.name}' is read-only")
    edited = await prov.update_task(task_id, base_revision=base_revision, **fields)
    if edited is not None:
        _announce()
    return edited


async def engine_owned_refusal(
    task_id: str, fields: Any, *, provider_name: str | None = None
) -> str:
    """Why a NON-ENGINE write to ``task_id`` must be refused, or ``""`` when it may proceed.

    The single-writer contract on a workflow-managed task, enforced (#390). ``materialize``
    owns the rule and the message; this is the one place that resolves a task ID into the row
    the rule needs, so the three user/agent doors onto the write path — ``PUT /api/tasks``,
    ``POST /api/tasks/bulk`` with ``op: update``, and the agent's ``task_update`` tool — share
    one reading instead of each re-deriving which fields the engine owns.

    🔴 **Deliberately NOT applied inside :func:`update_task`.** The contract is an actor
    asymmetry, not a field lock: the engine sets a managed task's ``status``/``preview``/
    ``evidence`` directly (``task_projection._write_projected_task``) and the loop writes task
    status through this very façade, so a guard at the façade would refuse the one writer that is
    allowed. The façade cannot know who is calling; a door can. That is why this is an opt-in
    function beside ``update_task`` rather than a branch inside it.

    Fails OPEN on a read it cannot perform. An unreadable or vanished task is not evidence of
    a violation, and turning a provider hiccup into a 409 on an ordinary edit would make the
    board unusable for the many to protect the few.
    """
    try:
        task = await get_task(task_id, provider_name)
    except Exception:
        logger.debug("engine-owned guard could not read task %s", task_id, exc_info=True)
        return ""
    if task is None:
        return ""
    from personalclaw.workflows.materialize import reject_write

    return reject_write(task, fields if isinstance(fields, dict) else {})


async def delete_task(task_id: str, provider_name: str | None = None) -> bool:
    prov = await _routed(task_id, provider_name)
    if prov is None:
        return False
    if prov.readonly:
        raise ValueError(f"Provider '{prov.name}' is read-only")
    deleted = await prov.delete_task(task_id)
    if deleted:
        _announce()
    return deleted


async def get_comments(task_id: str, provider_name: str | None = None) -> list[TaskComment]:
    prov = await _routed(task_id, provider_name)
    return await prov.get_comments(task_id) if prov is not None else []


async def add_comment(
    task_id: str, body: str, author: str = "", provider_name: str | None = None
) -> TaskComment | None:
    lasting_work.refuse(lasting_work.TASKS, lasting_work.CHANGE)
    prov = await _routed(task_id, provider_name)
    if prov is None:
        return None
    # A list row carries its task's comment count, so a comment changes the listing too.
    comment = await prov.add_comment(task_id, body, author)
    if comment is not None:
        _announce()
    return comment


async def delete_comment(task_id: str, comment_id: str, provider_name: str | None = None) -> bool:
    """Remove one comment. Routes exactly like the other write paths, including the
    read-only refusal — a projection provider must not be asked to forget a record it
    does not own."""
    prov = await _routed(task_id, provider_name)
    if prov is None:
        return False
    if prov.readonly:
        raise ValueError(f"Provider '{prov.name}' is read-only")
    removed = await prov.delete_comment(task_id, comment_id)
    if removed:
        _announce()
    return removed


async def task_graph(provider_filter: str | None = None) -> dict[str, Any]:
    """Adjacency + DependencyAnalysis for the writable native task set.

    Only the native provider owns a mutable DAG; read-only providers (project
    runtime) don't participate in dependency analysis.

    The fallback below is DELIBERATE and is the one door :func:`_resolve` is not applied
    to: an unaddressable ``provider_filter`` here means "this provider has no graph", which
    is a true statement about a registered provider too, so answering the native graph is
    the honest read rather than a refusal.
    """
    _ensure_native()
    prov = _providers.get(provider_filter or "native")
    if prov is None or not hasattr(prov, "graph"):
        prov = _providers["native"]
    return await asyncio.to_thread(prov.graph)  # type: ignore[attr-defined]


def _iso_to_epoch(text: str) -> float:
    """An ISO timestamp as epoch seconds; 0.0 when absent or unparseable.

    Unparseable reads as 0.0 rather than raising: a malformed `updated_at` should cost a task its
    recency tie-break, not take down the whole ready projection.
    """
    raw = (text or "").strip()
    if not raw:
        return 0.0
    try:
        from datetime import datetime

        return datetime.fromisoformat(raw.replace("Z", "+00:00")).timestamp()
    except Exception:
        return 0.0


def _rank_ready(ready: list[Task], task_map: dict[str, Task], *, now: float) -> list[Task]:
    """Order a ready set through the unified admission core.

    This function is the whole of the impurity the core refuses to carry: it reads the wall clock
    and the lease sidecars, builds one `AdmissionState`, and hands the pure comparator a snapshot.
    `admission.ready` then applies the SAME composed policy list the engine's frontier gets — the
    three capacity rules abstain on a `RESOURCE` request, and `Lease` is the one that speaks
    — so the board's exclusions and the engine's are one mechanism rather than two that agree today.

    The projection asks as `admission.OBSERVER`, an identity that never takes a lease, so a task
    another holder is actively holding is excluded while one whose lease has EXPIRED is not.

    `blocks_count` is counted over the FULL task map, not the ready subset: a ready task's value
    comes from the blocked tasks waiting on it, so counting only among its ready peers would score
    every bottleneck at zero — the exact opposite of the ranking's purpose.
    """
    from personalclaw.workflows import admission, pool

    dependents: dict[str, int] = {}
    for task in task_map.values():
        for prereq in task.prerequisite_ids():
            dependents[prereq] = dependents.get(prereq, 0) + 1

    leases: dict[str, pool.Lease] = {}
    for task in ready:
        lease = pool.read_lease(task.id)
        if lease is not None:
            leases[task.id] = lease

    state = admission.AdmissionState(now=now, holder=admission.OBSERVER, leases=leases)
    policies = admission.default_policies(
        admission.Limits(), single_active_feature=False, state=state
    )
    items = [
        admission.ReadyItem(
            item_id=task.id,
            title=task.title,
            priority=task.priority.value,
            blocks_count=dependents.get(task.id, 0),
            overdue=bool(task.due) and 0.0 < _iso_to_epoch(task.due) <= now,
            updated_at=_iso_to_epoch(task.updated_at),
        )
        for task in ready
    ]
    by_id = {task.id: task for task in ready}
    return [by_id[item.item_id] for item in admission.ready(items, policies)]


async def ready_tasks(
    project: str | None = None,
    task_list_id: str | None = None,
    *,
    mine_only: bool = True,
) -> list[Task]:
    """Tasks that can be started now (no unfinished prerequisites), RANKED, optionally
    scoped to a project label or a task list.

    ``mine_only`` (default True) is the load-bearing guarantee for shared providers:
    a multi-tenant provider may return tasks assigned to
    other people, and those must never be counted or picked as the owner's work. This
    is the ONE funnel every work-selection path goes through — the ready-count
    endpoint and the agent's next-task tool both call it — so filtering here means
    nobody has to remember to filter downstream.

    Dependency readiness is still computed over the FULL set: a task of mine blocked
    by a colleague's unfinished prerequisite is genuinely not ready, and filtering
    before reconciliation would call it startable.

    The ORDER, and the exclusion of work another holder is leasing, come from the unified
    admission core. Before that this funnel returned provider order — so the one
    projection every work-selection surface reads had no ranking at all, while a second,
    complete ranking sat unwired in `pool.frontier`. Ranking LAST, after the ownership filter, is
    deliberate: an excluded colleague's task must not consume a position, and its dependents are
    still counted because readiness and value are different questions.
    """
    tasks, _ = await collect_tasks(project=project, task_list_id=task_list_id)
    task_map = {t.id: t for t in tasks}
    ready_ids = set(reconcile.ready_task_ids(task_map))
    # A task a workflow run manages for one of its own steps is nobody's to pick up, whoever is
    # asking: its run starts and ends it, and a write of its status from anyone else is refused
    # (`engine_owned_refusal`). Counted here, a run's step was "ready" on Home and offered to the
    # agent's next-task pick.
    ready = [
        t
        for t in tasks
        if t.id in ready_ids and not (t.workflow_binding is not None and t.workflow_binding.managed)
    ]
    if mine_only:
        from personalclaw.identity import current_username

        owner = current_username()
        if owner:
            ready = [t for t in ready if t.belongs_to(owner)]
    now = time.time()
    return await asyncio.to_thread(_rank_ready, ready, task_map, now=now)


async def search_tasks(
    query: str = "",
    statuses: list[str] | None = None,
    priorities: list[str] | None = None,
    tags: list[str] | None = None,
    project: str | None = None,
    task_list_id: str | None = None,
    sort_by: str = "relevance",
    limit: int = 50,
    offset: int = 0,
) -> tuple[list[Task], int]:
    """Full task search: case-folded substring over title+description, plus
    status/priority/tag/project/task-list filters and a sort key
    (relevance|created_at|updated_at|priority)."""
    # The same slice, so the same window (#2984) — this door reached it through its own
    # `int(body.get("limit", 50))` with no clamp at all.
    limit, offset = _page(limit, offset)
    tasks, _ = await collect_tasks(project=project, task_list_id=task_list_id)
    q = (query or "").strip().lower()
    status_set = {s for s in (statuses or []) if s}
    prio_set = {p for p in (priorities or []) if p}
    tag_set = {t for t in (tags or []) if t}

    def _score(t: Task) -> float:
        if not q:
            return 0.0
        return 2.0 * t.title.lower().count(q) + 1.0 * (t.description or "").lower().count(q)

    matched: list[tuple[float, Task]] = []
    for t in tasks:
        if status_set and t.status.value not in status_set:
            continue
        if prio_set and t.priority.value not in prio_set:
            continue
        if tag_set and not (tag_set & set(t.labels)):
            continue
        if q:
            score = _score(t)
            if score <= 0:
                continue
        else:
            score = 0.0
        matched.append((score, t))

    if sort_by == "relevance" and q:
        matched.sort(key=lambda st: (st[0], st[1].created_at), reverse=True)
    elif sort_by == "priority":
        weight = {
            TaskPriority.CRITICAL: 5,
            TaskPriority.HIGH: 4,
            TaskPriority.MEDIUM: 3,
            TaskPriority.LOW: 2,
            TaskPriority.TRIVIAL: 1,
        }
        matched.sort(key=lambda st: (weight.get(st[1].priority, 3), st[1].created_at), reverse=True)
    elif sort_by == "created_at":
        matched.sort(key=lambda st: st[1].created_at, reverse=True)
    else:  # updated_at (default fallback)
        matched.sort(key=lambda st: st[1].updated_at or st[1].created_at, reverse=True)

    results = [t for _, t in matched]
    total = len(results)
    return results[offset : offset + limit], total
