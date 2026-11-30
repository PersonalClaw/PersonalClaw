"""Core features: the contracts this core offers apps, by name.

Every core built between two releases reads the same version (``personalclaw.__version__``), so a
version floor (``minPersonalClawVersion``) cannot tell a core that has a contract from one built
before it: an app that relies on the newer contract installs on the older core and quietly does
less. A feature name can. The change that adds a contract an app relies on adds its name here, so a
core offers the name exactly when it offers the contract.

Names, not a contract number: changes made side by side each add their own name and land as the
union of them, where two of them raising one number would land as one number for two contracts.
And a name says, in the refusal the owner reads, what the app needs.

An app declares the names it needs in ``app.json`` (``requiresCoreFeatures``), and a core that
lacks one refuses to review, install, update or switch the app on, naming it
(:func:`personalclaw.apps.core_version.check_core_compatibility`). An app asks :func:`core_has`
(``personalclaw.sdk.features``) about a feature it can do without, and says so when it is missing.

A name is a published surface: once it ships it stays, and so does what it promises
(``tests/test_core_features.py`` holds each name to its contract). Stdlib only, so the manifest
parser and the Store's catalog scans read it without importing the rest of core.
"""

from __future__ import annotations

import re

#: A channel's approval prompt offers the answers core hands it in the approval brief,
#: ``approval_brief_for(event)["answers"]`` (``channel_delivery.ApprovalAnswer``: Allow once and
#: Deny, and Allow for this chat when the prompt is asked in the chat that asks), and a press
#: resolves the prompt with the pressed answer's ``key``. A core without it sends a brief with no
#: answers, so a prompt that offers the brief's answers has nothing to offer.
APPROVAL_ANSWERS = "approval-answers"

#: A channel that runs a conversation itself offers core the owner's message before its own turn
#: (``GatewayServices.answer_channel_reply(provider, msg, is_dm=…)``): core takes the owner's
#: answer to the Morning triage digest that DM received (``3 yes``), answers it as the digest's card
#: does, says in the DM what it did, and returns True, so the channel runs no turn for it; anything
#: else returns False and stays the channel's. A core without it has no such method on the services
#: handle, so an app that calls it fails on every direct message.
DIGEST_REPLIES = "digest-replies"

#: An app can stream a download through the egress guard: ``personalclaw.sdk.net.open_url`` opens
#: a URL with every request it sends, each redirect hop included, asked of the guard first under
#: the connector policy and the owner's Network egress settings, and raises ``EgressBlocked`` for
#: a refused one before it is sent. A core without it has no ``open_url``, so an app that imports
#: it does not load.
GUARDED_DOWNLOAD = "guarded-download"

#: An app sends its requests with HTTP clients the egress guard is inside, from
#: ``personalclaw.sdk.net``: ``http_client`` and ``sync_http_client`` (httpx) and ``http_session``
#: (aiohttp), each asking the guard about every request it sends, each redirect hop included, under
#: the owner's Network egress settings, and raising ``EgressBlocked`` for a refused one before it is
#: sent. ``RequestGuard`` is that guard for a client library that takes no HTTP client: the app asks
#: its ``ask(url)`` from the library's own hook before each request. A core without it has none of
#: the four, so an app that imports them does not load.
GUARDED_CLIENTS = "guarded-clients"

#: A channel that runs a conversation itself keeps no trust of its own: its approval prompt for a
#: call of that conversation offers what the chat's card offers, Allow for this chat included
#: (``approval_brief_for(event, chat=<session key>)``), ``answer_in_chat`` makes the pressed Allow
#: for this chat that chat's Trust in PersonalClaw (shown in the chat, and switched off there), and
#: ``chat_grant`` says who approves a later call without asking, by the decision the chat's runner
#: makes (an operator's hook pattern, what the call declares, the chat's grants, each held to the
#: allowed hosts and the operator ceiling), so the channel approves no call on its own. A core
#: without it has neither function, so an app that imports them does not load.
CHAT_TRUST = "chat-trust"

#: A channel that runs a conversation itself refuses a call the deny-list refuses before it
#: approves or asks about it: ``screen_tool_call(hooks, title, tool_input)`` is the hook chain's
#: verdict on the call, read on the command it would run (given as text or as a list of words) as
#: well as on its title, the one screen every approval path in core asks first. A core without it
#: has no ``screen_tool_call``, so an app that imports it does not load.
TOOL_CALL_SCREEN = "tool-call-screen"

#: A channel that runs a conversation itself asks the operator's blocking hooks about each call its
#: turn asks about, past the deny-list and before it approves the call or asks anyone, at the step
#: every path in core asks them: ``await ask_pre_tool_hooks(event, agent=<the agent the
#: conversation runs as>)`` fires the ``PreToolUse`` hooks bound to that agent and answers whether
#: the call is refused (``.refused``), why in core's words (``.note``) and its audit row's fields
#: (``.audit_row()``). A hook that blocks the call or fails to run refuses it. A core without it has
#: no ``ask_pre_tool_hooks``, so an app that imports it does not load.
PRE_TOOL_HOOKS = "pre-tool-hooks"

#: A channel that runs a conversation on an agent CLI reports each call the CLI ran without asking
#: (one whose result arrives with no permission request before it) the one way every host in core
#: does: ``await report_ungated_call(provider, card, session_key=…, on_ungated=…)`` judges the
#: call by core's record of what the CLI asks about, hands the channel the call (``UngatedCall``)
#: for its answer (``HostAnswer``: whether the turn stops, and the posture it judged that by),
#: writes the call's one log line and ``ungated`` audit row as the app that asked for the session's
#: runtime, and stops the turn when the answer says so; a session that is not the runtime's, or not
#: the app's, is refused. ``ungated_call_note`` is what the channel says of it. A core without it
#: has no ``report_ungated_call``, so an app that imports it does not load.
UNGATED_CALLS = "ungated-calls"

#: A provider's ``settingsCheck`` (``module.path:function``) is asked before every route saves
#: the app's settings, with the settings the provider will read and each secret masked; a sentence
#: back refuses the save in the app's words and nothing is written. It runs off the event loop and
#: bounded, and one that cannot run refuses the save. A core without it never asks, so an app that
#: relies on its check declares it.
SETTINGS_CHECK = "settings-check"

#: A chat's link to a channel thread names the channel the thread is on, and that is where the
#: chat answers: ``link_channel(chat, thread, channel_id, provider=…)`` on the dashboard state a
#: channel is handed links a chat there (moving it off any thread it was on; the owner's own DM it
#: left is told where it went), and ``SessionManager.get_channel_provider(key)`` says which channel
#: a session is on. A core without it takes no ``provider``, so an app that links a chat with one
#: fails to link it.
LINKS_NAME_THEIR_CHANNEL = "links-name-their-channel"

#: A turn a channel writes for a conversation it runs itself names the channel it came on:
#: ``save_conversation_turn(log, key, user_text, assistant_text, source_thread=…, source_user=…,
#: source_channel=…)`` records the channel on each line, beside its thread and sender, and memory
#: takes a line as the owner's own words only when its sender is the owner that channel keeps
#: (``owner_id_for``), so another person in the conversation is never read as the owner. A line a
#: channel takes into a chat itself (a thread it imports) records the same with ``arrived_on(thread,
#: sender, channel)`` as its ``source``. A core without it takes no ``source_channel``, so a channel
#: app that names one fails to save its turns.
TURNS_NAME_THEIR_CHANNEL = "turns-name-their-channel"

#: A model's stream an app reads is closed the moment the app stops reading it:
#: ``personalclaw.sdk.model.closing_stream(events)`` reads *events* inside a block, and leaving the
#: block by any way out (the terminal event, a ``break``, an error, a cancel) closes the stream at
#: once, and with it every stream beneath it. An agent CLI's turn closed part way tells the agent
#: to stop and gives its session back, so the session's next prompt is sent as soon as the agent
#: has answered, never when the interpreter collects the stream. A core without it has no
#: ``closing_stream``, so an app that imports it does not load.
CLOSING_STREAMS = "closing-streams"

#: A model app that reads its provider's own wire reads it through
#: ``personalclaw.sdk.model.until_terminal(events, ends=…, adapter=…, missing=…)``: a stream that
#: ends before the event its protocol ends an answer with raises ``AnswerCutOff`` (cut off, never
#: complete), so the app emits nothing it emits only once its answer has ended (its tool calls, its
#: terminal event), the turn ends saying the answer was cut off, and the log names the app's stream
#: and the event that never came. A core without it has no ``until_terminal``, so an app that
#: imports it does not load.
CUT_OFF_ANSWERS = "cut-off-answers"

#: A turn a channel runs itself keeps each approval it asked on its own prompt, as it ended, in the
#: conversation's log: ``save_conversation_turn(…, approvals=[approval_answered(event, ended), …])``
#: writes them inside the turn, as PersonalClaw's own chat writes its own, and the chat the
#: dashboard has open for the conversation gets them too. The memory passes read them, so nothing of
#: a turn in which the owner refused a change to her memory is kept another way. A core without it
#: has no ``approval_answered``, so an app that imports it does not load.
APPROVALS_IN_TURNS = "approvals-in-turns"

#: A turn a channel runs itself names who asked for it: ``with turn_asked_by(session_key,
#: arrived_on(thread, sender, channel)):`` around the turn says whose message it answers, and while
#: it runs what its tools would change of the owner's memory waits for her own word unless that
#: sender is the owner the channel keeps (``owner_id_for``), as for a turn the door hands a chat. A
#: core without it has no ``turn_asked_by``, so an app that imports it does not load.
TURNS_NAME_WHO_ASKED = "turns-name-who-asked"

#: A channel message runs once: the door takes each message once, by the channel's own id for it
#: in the chat it came in (``ChannelMessage.message_id`` with its ``channel_id``), and a delivery of
#: it made again (while its turn runs, after it finished or failed, after a restart) is answered
#: ``already_received`` and changes nothing; a message with no id is refused. A channel that acts on
#: a message itself before the door or instead of it claims it first
#: (``personalclaw.sdk.channel.claim_message(provider, msg)``: True the first time, False for a
#: delivery made again), and the door takes a message its channel claimed, once. A core without it
#: has no ``claim_message``, so an app that imports it does not load.
MESSAGES_RUN_ONCE = "messages-run-once"

#: A channel keeps no owner but the one its owner pairing named: ``paired_owner(provider)`` says
#: who that is, ``forget_owner(provider, owner_id)`` has core forget any other owner it holds for
#: the channel (its own owner key, its trust list, and the shared key, which then no longer answers
#: for it), and ``CANNED_OWNER_PAIRED_REPLY`` is what the channel says to the code that paired its
#: owner, all in ``personalclaw.sdk.channel``. A core without it has none of the three, so an app
#: that imports them does not load.
PAIRED_OWNER = "paired-owner"

#: An Inbox source hands core the owner's instruction for a message beside its words
#: (``IncomingMessage.instruction`` beside ``text``, from ``personalclaw.sdk.inbox``), word for word
#: as one of the app's settings holds it. Core takes it as hers when the app's manifest declares
#: that setting an instruction (``x-meta.instruction: true`` on a string property of its settings
#: schema) or gives the setting it as its default, and refuses anything else handed over as one; a
#: fire on the message hands its action her instruction first, outside any fence, then the
#: message fenced once with where it came from. A core without it has no ``instruction`` on
#: ``IncomingMessage``, so an app that hands one over fails to poll.
MESSAGE_INSTRUCTIONS = "message-instructions"
#: A model app declares the reasoning-effort levels each of its models takes, and the composer
#: offers a chat on that model exactly those: ``ModelInfo(efforts=[…])`` on its record of the model,
#: ``register_branded_app(spec, efforts_of=…)`` reading its vendor's records, or a curated
#: ``fallback_models`` row's ``efforts`` key, ``[]`` declaring none. A model whose app says nothing
#: of efforts declares what core's own wire sends it, and ``personalclaw.sdk.model.wire_efforts
#: (protocol, model_id)`` says which levels those are, for an app with a catalog of its own. A core
#: without it has no ``wire_efforts``, so an app that imports it does not load.
MODEL_EFFORTS = "model-efforts"

#: A model app on a wire of its own can ask which models take adaptive thinking:
#: ``personalclaw.sdk.model.thinks_adaptively(model_id)`` answers by the rule core's
#: Anthropic-compatible wire asks a model by, in any spelling of its id. A core without it has no
#: ``thinks_adaptively``, so an app that imports it does not load.
ADAPTIVE_THINKING = "adaptive-thinking"

#: A model app asks what output cap a request to a model sends when neither the operator nor the
#: call set one: ``personalclaw.sdk.model.default_output_cap(model_id, ceiling=None)`` answers
#: 32,000 for a model that thinks adaptively (its thinking is spent out of the same cap) and 4,096
#: for any other, never above the *ceiling* the app knows, as core's Anthropic wire sends. A core
#: without it has no ``default_output_cap``, so an app that imports it does not load.
THINKING_OUTPUT_CAP = "thinking-output-cap"

#: An app reads everything waiting on the owner as one list: ``GET /api/waiting`` serves
#: ``{"waiting": [item, …], "unreadable": [kind, …]}``, each item ``{id, kind, work, session, brief,
#: consequence, risk, asked_at, age_secs, expires_at, current, interrupt, answer, route}``, by
#: consequence and then age (``personalclaw.waiting``), and a ``waiting_changed`` frame carrying
#: nothing says the list moved. An app whose manifest declares ``/api/waiting`` reads all of it but
#: the asks only your Inbox raised (``waiting.INBOX_KINDS``: your Inbox is yours alone), with
#: nothing that answers an item, and its socket hears the frame. A core without it has no such
#: route, so an app that reads the list there reads nothing. Since 0.3.9 each item also carries
#: ``project_id`` and ``loop_kind`` (``personalclaw.work_project``); a core that offers the name but
#: was built before serves neither, so an app reads a missing one as ``""``: no project, no loop.
WAITING_LIST = "waiting-list"

#: An app reads the live work as one list: ``GET /api/running`` serves ``{"running": [row, …],
#: "finished": [row, …]}``, each row ``{work, kind, name, agent, phase, line, since, started_at,
#: route, session, blocked, waiting}`` (``personalclaw.running_now``), ``GET /api/running/count``
#: counts it, and a ``running_changed`` frame names the work that moved. An app whose manifest
#: declares ``/api/running`` reads the rows of the work its socket hears of. A core without it has
#: no such route, so an app that reads the list there reads nothing. Since 0.3.9 each row also
#: carries ``project_id`` and ``loop_kind`` (``personalclaw.work_project``); a core that offers the
#: name but was built before serves neither, so an app reads a missing one as ``""``.
RUNNING_LIST = "running-list"

#: Each provider in an app's manifest may carry an ``id`` and a ``label`` (and ``renamedFrom``),
#: the app a top-level ``retiredCapabilities``, and core keeps each provider as its own capability,
#: ``<app>/<id>``, so an app may declare one type more than once. A core without it drops the ids,
#: and an app with two providers of one type collides with itself there.
CAPABILITY_IDS = "capability-ids"

#: A model provider takes an output cap for one request: core's ``complete(…, max_tokens=…)`` is
#: sent ``max_tokens`` only by a provider that declares ``takes_output_cap`` (``ModelProvider``),
#: which holds it to its own configured cap and its model's ceiling. Core sends one once in a turn,
#: on the request after a tool call was cut at the output limit, at twice what that call stopped
#: at (#5795). A core without it reads no ``takes_output_cap`` and sends no ``max_tokens``, so an
#: app's tool call cut at its limit is asked again at the same limit there.
PER_CALL_OUTPUT_CAP = "per-call-output-cap"

#: An app's settings come in two parts (#3842): a top-level ``settings`` schema for the account
#: every capability shares, stored in ``data/config.json``, and each capability's own
#: ``settingsSchema``, stored in ``data/capabilities/<id>.json``;
#: ``ProviderSettings.load(app, capability)`` reads one capability's (the account's merged with its
#: own) and ``ProviderSettings.load_account(app)`` the account's. A core without it keeps one
#: settings file, so an app that declares ``settings`` declares this and such a core refuses it
#: rather than running it without its capabilities'.
ACCOUNT_SETTINGS = "account-settings"

#: A model app says whether its vendor may train on the prompts and answers sent to a model:
#: ``BrandedProviderSpec(trains_on_inputs={model_pattern: bool})``, or ``register_type(...,
#: trains_on_inputs=)`` for a type registered without a spec, keyed and matched as its prices are.
#: PersonalClaw labels such a model "May train on what you send", never chooses it for the owner on
#: its own (the router's own ordering, a use case bound to nothing) and has an Incognito or
#: Temporary chat refuse it before anything is sent; a model on this machine reads as never trained
#: on, and one its app says nothing of as not declared (``llm/model_facts``). A core without it has
#: no such field, so an app that declares it does not load.
MODEL_TRAINING_FACTS = "model-training-facts"

#: Every feature this core offers. A name is added with its contract and never taken away.
CORE_FEATURES: frozenset[str] = frozenset(
    {
        ACCOUNT_SETTINGS,
        ADAPTIVE_THINKING,
        APPROVAL_ANSWERS,
        APPROVALS_IN_TURNS,
        CAPABILITY_IDS,
        CHAT_TRUST,
        CLOSING_STREAMS,
        CUT_OFF_ANSWERS,
        DIGEST_REPLIES,
        GUARDED_CLIENTS,
        GUARDED_DOWNLOAD,
        LINKS_NAME_THEIR_CHANNEL,
        MESSAGE_INSTRUCTIONS,
        MESSAGES_RUN_ONCE,
        MODEL_EFFORTS,
        MODEL_TRAINING_FACTS,
        PAIRED_OWNER,
        PER_CALL_OUTPUT_CAP,
        PRE_TOOL_HOOKS,
        RUNNING_LIST,
        SETTINGS_CHECK,
        THINKING_OUTPUT_CAP,
        TOOL_CALL_SCREEN,
        TURNS_NAME_THEIR_CHANNEL,
        TURNS_NAME_WHO_ASKED,
        UNGATED_CALLS,
        WAITING_LIST,
    }
)

#: The shape of a feature name: lowercase words joined by hyphens.
FEATURE_NAME_RE = re.compile(r"^[a-z][a-z0-9]*(?:-[a-z0-9]+)*$")


def core_has(feature: str) -> bool:
    """Whether this core offers *feature*, one of :data:`CORE_FEATURES`."""
    return feature in CORE_FEATURES
