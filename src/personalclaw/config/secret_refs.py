"""Secret settings live in the credential store; a settings FILE carries only a reference.

🔴 **THE DEFECT.** Five kinds of settings record persisted a credential inline, in plaintext:

* core ``config.json`` ``providers[].options`` — the key typed in Settings → Providers → Add
  instance landed as ``options.api_key`` (measured on the real image, at mode 0644);
* an app's own settings, ``apps/<app>/data/config.json`` — slack-channel's Bot and App tokens,
  which a keep-data uninstall then parked, tokens and all, in ``apps/.<app>.data``;
* a multi-instance provider's records, ``extensions/<app>/instances/<id>.json``;
* an MCP server's ``env`` and ``headers`` in ``mcp.json``, copied into the agent config
  ``agents/personalclaw.json`` (see "MCP server specs" below);
* the webhook token, ``hooks.webhook_token`` in ``config.json`` (see "core config.json").

Every snapshot and every export captures all of them, so each plaintext key also left the machine
in every archive. The config round-trip contract already said secrets go in the credential store;
nothing at those writers enforced it.

**The mechanism.** A settings record has two forms. The LOGICAL form is what every caller reads
and writes — real values, exactly as before. The STORED form is what reaches the disk: each
secret field's value is saved to the credential store (:mod:`personalclaw.config.credentials`,
the keychain / ``.env`` store the Secrets panel and the HF token already use — not a second
store) under a key this record OWNS, and the field holds ``{{secret:<key>}}`` instead — the
reference syntax workflows and triggers already use (``workflows.secrets.SECRET_BINDING_RE``).
:func:`store` turns logical into stored at the writers; :func:`resolve` turns stored into logical
at the readers. A provider factory, a channel transport and a settings form therefore keep
receiving the value, and no app has to change to stop persisting its secrets.

**Which fields are secret.** The union of the fields the owning app DECLARES
``x-meta.sensitive`` and every field whose NAME is credential-shaped
(:func:`~personalclaw.apps.secret_fields.is_credential_field_name`, the one definition the
manifest rail also uses). The declaration is the truth when the schema is available; the name
still catches the field when it is not (a provider type whose app has not loaded yet).

**Ownership.** The store key encodes its owner — ``PCSECRET_PROVIDER_…``, ``PCSECRET_APP_…``,
``PCSECRET_INSTANCE_…``, ``PCSECRET_MCP_…``, ``PCSECRET_CONFIG_…`` — deterministically, so
re-saving a record re-uses its key and deleting
the record (or uninstalling the app) removes exactly what it owned, by prefix.

🔴 **A reference resolves only against its own owner's credentials.** Every record belongs to
core or to one app (:attr:`SecretOwner.app`), and a reference in it names a key — any key, since
a settings file is text an app can write. :func:`resolve` used to read whatever it named, so a
reference in one app's settings to another app's token, or to a provider key, handed that value
to the first app. Now a record resolves only keys its owner holds (:meth:`SecretOwner.holds`):
an app its own settings' and instances' keys; core everything no app holds, which includes the
Secrets-panel vault (``{{secret:MY_VAULT_KEY}}`` typed into a provider's settings by hand). A
reference to another owner's key is refused — at :func:`resolve`, where the consumer gets
:class:`ForeignSecretReference` and the security log a row, and at :func:`store`, where a save is
refused with what to do instead. There is deliberately no grant: an app that needs a key has it
stored under the app, by typing it into that app's own setting. A reference a record does not
OWN (a vault key in a provider's settings) is never deleted by it: it belongs to the vault.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from personalclaw.config.credentials import (
    OWNED_KEY_PREFIX,
    credential_names,
    delete_credential,
    get_credential,
    save_credential,
)
from personalclaw.workflows.secrets import SECRET_BINDING_RE

logger = logging.getLogger(__name__)


# ── references ──────────────────────────────────────────────────────────────


def make_ref(key: str) -> str:
    """The reference a settings file holds in place of the value stored under ``key``."""
    return "{{secret:" + key + "}}"


def ref_key(value: Any) -> str | None:
    """The store key ``value`` references, when ``value`` is exactly one reference."""
    if not isinstance(value, str):
        return None
    match = SECRET_BINDING_RE.fullmatch(value.strip())
    return match.group(1) if match else None


# ── owners ──────────────────────────────────────────────────────────────────


def _segment(text: str, limit: int) -> str:
    """``text`` as an env-var-safe segment. Never contains ``__`` — that is the separator."""
    seg = re.sub(r"[^A-Za-z0-9]+", "_", text).strip("_").upper()[:limit].rstrip("_")
    return seg or "X"


def _digest(text: str) -> str:
    """A short, stable disambiguator: two names that segment alike still get two keys."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:8].upper()


#: Where an APP's keys live: its settings and its instances. No core record resolves one.
_APP_KEY_PREFIXES = (f"{OWNED_KEY_PREFIX}APP_", f"{OWNED_KEY_PREFIX}INSTANCE_")


@dataclass(frozen=True)
class SecretOwner:
    """The settings record a stored secret belongs to, and whose record that is.

    ``prefix`` (ends in ``__``) is the record's own namespace — every key :func:`store` mints
    for it — so :meth:`owns` is "this record put it there". ``app`` is who the record belongs
    to: an app by name, or ``None`` for core. It has no default on purpose: a defaulted owner
    would silently read as core, and core holds every key no app does.
    """

    prefix: str
    app: str | None
    #: When set, the only prefixes a reference in this record may resolve: one account of an app
    #: with accounts holds that account's keys alone, never another account's (#3842).
    scope: tuple[str, ...] = ()

    def key(self, field_name: str) -> str:
        return f"{self.prefix}{_segment(field_name, 32)}"

    def owns(self, key: str) -> bool:
        return key.startswith(self.prefix)

    def owns_directly(self, key: str) -> bool:
        """Whether ``key`` is one of this record's own fields, not a key of a record nested under
        its prefix (a capability's, #3842). A field's key is the prefix plus one segment, which
        never holds ``__``; a nested owner's prefix always does."""
        return self.owns(key) and "__" not in key[len(self.prefix) :]

    def holds(self, key: str) -> bool:
        """Whether a reference in this record may resolve ``key``: a key stored under the
        record's own owner. An app holds its settings' and its instances' keys; core holds
        every key no app holds. An MCP server's keys are held by that server alone, since a
        key's name cannot say whose server minted it."""
        if self.owns(key):
            return True
        if self.scope:
            return key.startswith(self.scope)
        if self.app is not None:
            return key.startswith(app_owned_prefixes(self.app))
        return _core_holds(key)


def _core_holds(key: str) -> bool:
    """Whether a core record may resolve ``key``: it is no app's, no MCP server's, and no
    project's. A project's secret is read only by that project's runs (``secrets_vault``), and a
    settings record is no run of any project, so its name reads the global secret instead."""
    from personalclaw.secrets_vault import is_project_key

    return not key.startswith(
        (*_APP_KEY_PREFIXES, _MCP_OWNED_PREFIX, _TRIGGER_OWNED_PREFIX)
    ) and not is_project_key(key)


def _app_part(app: str) -> str:
    return f"{_segment(app, 32)}_{_digest(app)}"


def _instances_prefix(app: str) -> str:
    return f"{OWNED_KEY_PREFIX}INSTANCE_{_app_part(app)}__"


def provider_owner(name: str) -> SecretOwner:
    """A ``config.json`` ``providers[]`` instance, by its name. Core's."""
    return SecretOwner(
        f"{OWNED_KEY_PREFIX}PROVIDER_{_segment(name, 32)}_{_digest(name)}__", app=None
    )


def app_owner(app: str) -> SecretOwner:
    """An app's own settings file (``apps/<app>/data/config.json``). The app's."""
    return SecretOwner(f"{OWNED_KEY_PREFIX}APP_{_app_part(app)}__", app=app)


def account_owner(app: str, account: str | None = None) -> SecretOwner:
    """An app's account settings, the part every capability shares (#3842). The app's.

    The first account (``None``, ``data/config.json``) has :func:`app_owner`'s prefix, so a key
    stored before the split stays where it is and an older core still resolves it. A further
    account is an instance-store record, so it has :func:`instance_owner`'s, which every core
    already holds as the app's. Each account's capabilities nest under it
    (:func:`capability_owner`), so its own fields are the keys it
    :meth:`~SecretOwner.owns_directly`."""
    return app_owner(app) if account is None else instance_owner(app, account)


def within_account(owner: SecretOwner, account: SecretOwner) -> SecretOwner:
    """*owner*, holding only *account*'s keys (its own and its capabilities'): in an app with
    accounts, a record of one account resolves nothing of another's (#3842)."""
    return replace(owner, scope=(account.prefix,))


def capability_owner(app: str, capability: str, account: str | None = None) -> SecretOwner:
    """One capability's own settings for one account (#3842). The app's.

    Nested under the account's prefix, so the app holds it as before (and so does an older core,
    which resolves any key under the app's prefixes as the app's), removing the capability deletes
    exactly its keys (:func:`purge` over :attr:`SecretOwner.prefix`), and removing an account
    deletes its capabilities' with its own."""
    parent = account_owner(app, account).prefix
    return SecretOwner(f"{parent}CAP_{_segment(capability, 16)}_{_digest(capability)}__", app=app)


def instance_owner(app: str, instance_id: str) -> SecretOwner:
    """One record of a multi-instance provider (``extensions/<app>/instances/<id>.json``).
    The app's."""
    return SecretOwner(
        f"{_instances_prefix(app)}{_segment(instance_id, 16)}_{_digest(instance_id)}__", app=app
    )


#: The prefix every automation's own keys share (:func:`trigger_owner`).
_TRIGGER_OWNED_PREFIX = f"{OWNED_KEY_PREFIX}TRIGGER_"


def trigger_owner(trigger_id: str) -> SecretOwner:
    """One automation's action config in ``triggers.json``, by its id (``triggers.held_secrets``).
    Core's, and held by that automation alone, as an MCP server's keys are: no other record, and
    no other automation, resolves one (:func:`_core_holds`)."""
    return SecretOwner(
        f"{_TRIGGER_OWNED_PREFIX}{_segment(trigger_id, 16)}_{_digest(trigger_id)}__", app=None
    )


def is_trigger_key(key: str | None) -> bool:
    """Whether *key* is one an automation holds (:func:`trigger_owner`)."""
    return bool(key) and str(key).startswith(_TRIGGER_OWNED_PREFIX)


def refuse_foreign(values: Mapping[str, Any], *, owner: SecretOwner) -> None:
    """Refuse *values* when it references a key *owner* does not hold, before anything is stored
    (:class:`ForeignSecretReference`, with what to do instead): for a writer that stores only part
    of a record, which must still judge the whole of it."""
    _refuse_foreign(values, owner, operation="secrets.store", advise=True)


def app_owned_prefixes(app: str) -> tuple[str, ...]:
    """Every prefix an app's secrets are stored under: its settings and its instances."""
    return (app_owner(app).prefix, _instances_prefix(app))


# ── a reference to another owner's key ──────────────────────────────────────


class ForeignSecretReference(ValueError):
    """A settings record references a credential that belongs to a different owner.

    ``refs`` holds each ``(field, key)`` the record named that its owner does not hold. The
    message names the key and says so; raised by :func:`store` it also says what to do instead.
    A :class:`ValueError`, so every writer that already refuses an unstorable value refuses this
    one too, and relays the sentence.
    """

    def __init__(self, message: str, *, owner: SecretOwner, refs: tuple[tuple[str, str], ...]):
        super().__init__(message)
        self.owner = owner
        self.refs = refs


def _field_label(owner: SecretOwner, field_name: str) -> str:
    """The name the form shows for ``field_name``: the app schema's ``x-meta.label`` when the
    owner is an app that declares one, else the field's own name."""
    manifest = _app_manifest(owner.app) if owner.app is not None else None
    schemas = [getattr(getattr(manifest, "setup", None), "configSchema", None) or {}]
    for provider in manifest.all_providers() if manifest is not None else ():
        schemas.append(provider.settingsSchema or {})
    for schema in schemas:
        props = schema.get("properties") if isinstance(schema, dict) else None
        spec = props.get(field_name) if isinstance(props, dict) else None
        meta = spec.get("x-meta") if isinstance(spec, dict) else None
        label = meta.get("label") if isinstance(meta, dict) else None
        if isinstance(label, str) and label.strip():
            return label.strip()
    return field_name


def _app_label(app: str) -> str:
    manifest = _app_manifest(app)
    shown = getattr(manifest, "displayName", "") if manifest is not None else ""
    return shown.strip() if isinstance(shown, str) and shown.strip() else app


def _where_it_lives(key: str, owner: SecretOwner) -> str:
    """Whose ``key`` is, as the person reading the refusal knows it — a place, never a value.
    "A different owner" alone reads as nonsense to someone who stored the key themselves."""
    from personalclaw.secrets_vault import is_project_key

    if key.startswith(_APP_KEY_PREFIXES):
        return "another app's credential" if owner.app is not None else "an app's credential"
    if key.startswith(_MCP_OWNED_PREFIX):
        return "another MCP server's credential"
    if is_project_key(key):
        return "a project's own secret, which only that project's runs read"
    if key.startswith(OWNED_KEY_PREFIX):
        return "a credential of PersonalClaw's own settings"
    return "a credential in Settings → Secrets"


def _foreign_message(owner: SecretOwner, refs: tuple[tuple[str, str], ...], *, advise: bool) -> str:
    """What the consumer — or, with ``advise``, the person saving — is told: which key each
    field named, whose it is, that it belongs to a different owner, and (saving) what to do
    instead. Names keys and places, never a value."""
    labels = [_field_label(owner, name) for name, _ in refs]
    named = ", and ".join(
        f"{label} refers to {make_ref(key)}, {_where_it_lives(key, owner)}"
        for label, (_, key) in zip(labels, refs, strict=True)
    )
    one = len(refs) == 1
    who = _app_label(owner.app) if owner.app is not None else ""
    if who:
        consequence = f"so {who} cannot use {'it' if one else 'them'}"
    else:
        consequence = f"so {'it' if one else 'they'} cannot be used here"
    text = f"{named}. {'It belongs' if one else 'They belong'} to a different owner, {consequence}."
    if not advise:
        return text
    fields = " and ".join(labels)
    itself = "the key itself — not a reference —"
    if not who:
        return (
            f"{text} Type {itself} into {fields} instead, or refer to a credential in "
            "Settings → Secrets."
        )
    if owner.prefix.startswith(_instances_prefix(owner.app or "")):
        where = "on this instance in Settings → Models & Providers → Providers"
    elif owner.prefix.startswith(_MCP_OWNED_PREFIX):
        where = "on this server"
    else:
        where = f"on {who}'s Configure page"
    return f"{text} Store the key under {who} instead: type {itself} into {fields} {where}."


def _refuse_foreign(
    values: Mapping[str, Any], owner: SecretOwner, *, operation: str, advise: bool
) -> None:
    """Raise :class:`ForeignSecretReference` if ``values`` names a key ``owner`` does not hold.

    Runs BEFORE any value is read or stored, so a refused record reads nothing and leaves
    nothing behind. Each refused key gets its own security-log row naming who asked (the app,
    or core) and the key — never a value, which was never read.
    """
    refs = tuple(
        (str(name), key)
        for name, value in values.items()
        if (key := ref_key(value)) is not None and not owner.holds(key)
    )
    if not refs:
        return
    who = f"app:{owner.app}" if owner.app is not None else "core"
    for name, key in refs:
        logger.warning(
            "%s: %s names the credential %s, which belongs to a different owner — refused",
            who,
            name,
            key,
        )
        try:
            from personalclaw.sel import sel

            sel().log_api_access(
                caller=who,
                operation=operation,
                outcome="denied",
                source="secret_refs",
                resources=f"secret:{key}",
                error="the credential belongs to a different owner",
                metadata={"field": name},
            )
        except Exception:  # noqa: BLE001 — a log that cannot write must not un-refuse the read
            logger.warning("SEL audit failed for a refused secret reference", exc_info=True)
    raise ForeignSecretReference(
        _foreign_message(owner, refs, advise=advise), owner=owner, refs=refs
    )


# ── which fields ────────────────────────────────────────────────────────────


def secret_fields(settings: Mapping[str, Any], declared: Iterable[str] = ()) -> set[str]:
    """The declared sensitive fields, plus every credential-shaped field name present."""
    from personalclaw.apps.secret_fields import is_credential_field_name

    names = set(declared)
    names.update(k for k in settings if is_credential_field_name(k))
    return names


def _app_manifest(app: str) -> Any:
    """The app's manifest: from the live provider registry, else the installed copy on disk."""
    try:
        from personalclaw.providers.registry import get_provider_registry

        ext = get_provider_registry().get(app)
        if ext is not None:
            return ext.manifest
    except Exception:  # noqa: BLE001 — a registry that cannot answer falls back to disk
        logger.debug("provider registry unreadable while resolving %s's schema", app)
    try:
        from personalclaw.apps.manager import APP_MANIFEST_FILENAME, app_dir
        from personalclaw.apps.manifest import AppManifest

        path = app_dir(app) / APP_MANIFEST_FILENAME
        if path.is_file():
            return AppManifest.from_json_file(path)
    except Exception:  # noqa: BLE001 — no manifest means "declares nothing", never a crash
        logger.debug("manifest of %s unreadable while resolving its schema", app, exc_info=True)
    return None


def declared_app_fields(app: str) -> set[str]:
    """Fields ``app`` declares ``x-meta.sensitive`` — in its account ``settings``, in
    ``setup.configSchema`` and in every provider's ``settingsSchema``, the schemas that describe
    its settings."""
    from personalclaw.apps.secret_fields import sensitive_field_names

    manifest = _app_manifest(app)
    if manifest is None:
        return set()
    names = sensitive_field_names(getattr(manifest, "settings", None) or {})
    names |= sensitive_field_names(getattr(manifest.setup, "configSchema", None) or {})
    for provider in manifest.all_providers():
        names |= sensitive_field_names(provider.settingsSchema or {})
    return names


def declared_provider_type_fields(ptype: str) -> set[str]:
    """Fields the model app registering ``ptype`` declares ``x-meta.sensitive`` — the form
    Settings → Providers → Add instance renders from that app's ``settingsSchema``."""
    from personalclaw.apps.secret_fields import sensitive_field_names

    try:
        from personalclaw.providers.registry import get_provider_registry, model_provider_type

        extensions = get_provider_registry().list_by_type("model")
    except Exception:  # noqa: BLE001 — no registry: the name rule still applies
        return set()
    names: set[str] = set()
    for ext in extensions:
        if model_provider_type(ext) == ptype:
            names |= sensitive_field_names(ext.provider_config.settingsSchema or {})
    return names


# ── the two forms ───────────────────────────────────────────────────────────

#: The one character no stored value may hold: an environment variable ends at NUL, so a child
#: process would receive a different value from the one the user entered.
_UNSTORABLE_CHAR = "\x00"


def _is_display_mask(value: Any) -> bool:
    """Whether *value* is the mask a stored value is shown as (``secret_fields.SECRET_MASK``).

    A form round-trips what it was shown, so the mask can arrive where a value belongs. It is never
    a credential: storing it would replace the real value with eight bullets.
    """
    from personalclaw.apps.secret_fields import SECRET_MASK

    return isinstance(value, str) and value.strip() == SECRET_MASK


def _unstorable_reason(value: Any) -> str:
    if _is_display_mask(value):
        return "it is how PersonalClaw shows a saved value, not a value it can save"
    return "it contains a NUL character, which no credential can hold"


def _unstorable_message(name: str, value: Any = "") -> str:
    if _is_display_mask(value):
        return (
            f"{name}: {value.strip()} is how PersonalClaw shows a saved value, not a value it can "
            "save. Type the value to store."
        )
    return f"{name}: the value contains a NUL character, which no credential can hold"


def _login_in_address(value: Any) -> bool:
    """Whether *value* holds an address with a credential written into it: a URL whose login has a
    password (``https://ada:pw@host``) or is shaped like a token (``https://<token>@github.com``),
    or an scp-style address with a password (``ada:pw@host:path``). Read the way the redactor reads
    an address's login (``address_logins``), with a token told by a format the redactor knows or by
    its shape (``address_logins.looks_like_token``): the foundation's own pieces, so the store
    imports nothing above it. A user name alone (``ssh://git@host``, ``https://ada@bitbucket.org``)
    is not one: it is how many hosts write an address, and no secret."""
    if not isinstance(value, str) or "@" not in value:
        return False
    from urllib.parse import unquote

    from personalclaw.address_logins import looks_like_token, redact_scp_logins, url_userinfo_spans
    from personalclaw.security import redact_credentials

    for start, end, scheme in url_userinfo_spans(value):
        login = value[start + len(scheme) + 3 : end - 1]
        if ":" in login:
            return True
        plain = unquote(login)
        if looks_like_token(plain) or redact_credentials(plain)[1]:
            return True
    return bool(redact_scp_logins(value)[1])


def _refuse_logins_in_clear(
    settings: Mapping[str, Any], declared: Iterable[str], previous: Mapping[str, Any] | None
) -> None:
    """Refuse a setting kept as plain text that this write gives an address with a credential in
    it (:func:`_login_in_address`): it would be saved, shown back and exported as typed. A value
    the write leaves as *previous* had it is not judged here: one saved before is the app's to
    clear where it uses it, and a save of another setting must not fail on it."""
    secret = secret_fields(settings, declared)
    before = previous or {}
    for name, value in settings.items():
        if name not in secret and value != before.get(name) and _login_in_address(value):
            raise ValueError(
                f"{name}: the address has a password or token written into it, and {name} is "
                "saved as plain text. Take the credential out of the address and enter it in a "
                "setting kept as a secret."
            )


def resolve(settings: Mapping[str, Any] | None, *, owner: SecretOwner) -> dict[str, Any]:
    """The LOGICAL form: every top-level field holding a reference gets the stored value.

    ``owner`` is the record the settings are — the one :func:`store` wrote them for — and a
    reference resolves only a key that owner holds (:meth:`SecretOwner.holds`). A reference to
    another owner's key raises :class:`ForeignSecretReference` before any value is read, and the
    refusal is in the security log. Required, never defaulted: a default owner would be core.

    A reference whose key the store does not hold resolves to ``""``: the field reads as UNSET,
    so a provider falls back to its env var or reports "no API key configured" — it never sends
    the placeholder upstream as though it were a credential.
    """
    out = dict(settings or {})
    _refuse_foreign(out, owner, operation="secrets.resolve", advise=False)
    for name, value in out.items():
        key = ref_key(value)
        if key is not None:
            out[name] = get_credential(key)
    return out


def store(
    settings: Mapping[str, Any] | None,
    *,
    owner: SecretOwner,
    declared: Iterable[str] = (),
    previous: Mapping[str, Any] | None = None,
    wrote: set[str] | None = None,
    refuse_logins: bool = True,
) -> dict[str, Any]:
    """The STORED form of LOGICAL ``settings``, with each secret value moved into the store.

    This is a WRITE someone is making to the record — a settings form, an app saving its own
    settings — so a reference to a key ``owner`` does not hold is refused before anything is
    stored: :class:`ForeignSecretReference`, whose message says what to do instead. (The boot
    move and the whole-document writers use :func:`_move_into_store`, which judges no
    reference: one already on disk is refused where it is used, and must not stop a move.)

    ``previous`` is the record's stored form before this write: an owned key it referenced that
    this form no longer does is deleted, so a rotated-away or cleared credential does not linger.
    The reference is written only after the store has provably kept the value — a write that
    would otherwise record a pointer to nothing fails instead (:class:`OSError`).

    Raises :class:`ValueError` for a value no credential can hold: one with a NUL character,
    which no environment variable or keychain entry carries, or the display mask
    (``SECRET_MASK``) with nothing in ``previous`` to keep. A mask over a stored value keeps that
    value's reference, so a form saved as it was shown changes nothing. A multi-line value (a PEM
    key, a service-account JSON) is stored like any other; ``.env`` keeps it on one line, quoted.
    Surrounding whitespace is dropped — it is never part of a key or a token, and a pasted value
    often carries a trailing newline.

    ``wrote``, when given, gets each key this write stored a value under: with the stored form
    compared to ``previous``, it tells a caller whether the write changed anything, a value given
    again under the same key included, and no value is read back to tell.

    A setting kept as plain text that this write gives an address with a password or token in it
    is refused too (:class:`ValueError`, naming the setting), before anything is stored: it would
    be saved and shown back as typed. ``refuse_logins=False`` is for a writer that carries what is
    already on disk (a move to a renamed capability) and for core's own provider records, whose
    base address a proxy may sign in to with no setting of its own to hold the password.
    """
    _refuse_foreign(settings or {}, owner, operation="secrets.store", advise=True)
    if refuse_logins:
        _refuse_logins_in_clear(settings or {}, declared, previous)
    return _move_into_store(
        settings, owner=owner, declared=declared, previous=previous, wrote=wrote
    )


def _move_into_store(
    settings: Mapping[str, Any] | None,
    *,
    owner: SecretOwner,
    declared: Iterable[str],
    previous: Mapping[str, Any] | None,
    wrote: set[str] | None = None,
) -> dict[str, Any]:
    """:func:`store` without its judgment of references — see there."""
    out = dict(settings or {})
    for name in sorted(secret_fields(out, declared)):
        value = out.get(name)
        if not isinstance(value, str) or ref_key(value) is not None:
            continue
        value = value.strip()
        if not value:
            continue
        if _is_display_mask(value):
            # A field left as it was shown keeps what it already references. With nothing stored
            # there is nothing to keep, and the mask itself is never stored as the value.
            kept = (previous or {}).get(name)
            if ref_key(kept) is None:
                raise ValueError(_unstorable_message(name, value))
            out[name] = kept
            continue
        if _UNSTORABLE_CHAR in value:
            raise ValueError(_unstorable_message(name))
        key = owner.key(name)
        save_credential(key, value)
        if get_credential(key) != value:
            raise OSError(f"the credential store did not keep {name!r}; nothing was written")
        out[name] = make_ref(key)
        if wrote is not None:
            wrote.add(key)
    _delete_orphans(previous, out, owner)
    return out


def _delete_orphans(
    previous: Mapping[str, Any] | None, current: Mapping[str, Any], owner: SecretOwner
) -> None:
    """Delete each key of *owner*'s own that *previous* referenced and *current* no longer does.
    Only a key the record owns directly: one nested under its prefix is another record's (an
    account's capability, #3842), and a reference to it dropped here leaves it where it is."""
    before = {k for v in (previous or {}).values() if (k := ref_key(v)) and owner.owns_directly(k)}
    after = {k for v in current.values() if (k := ref_key(v))}
    for key in sorted(before - after):
        delete_credential(key)


def owned_field_names(stored: Mapping[str, Any] | None, owner: SecretOwner) -> list[str]:
    """Names of the fields in a STORED record that reference a key ``owner`` holds.

    Presence only — the value is never read, so a list surface can say "a key is saved"
    without holding one.
    """
    held = set(credential_names())
    return sorted(
        name
        for name, value in (stored or {}).items()
        if (k := ref_key(value)) and owner.owns(k) and k in held
    )


def count_owned(prefixes: Iterable[str]) -> int:
    """How many stored secrets live under ``prefixes``. Names only; no value is read."""
    wanted = tuple(prefixes)
    return sum(1 for k in credential_names() if k.startswith(wanted))


def count_direct(owner: SecretOwner) -> int:
    """How many stored secrets are *owner*'s own fields, leaving out every record nested under
    its prefix (:meth:`SecretOwner.owns_directly`). Names only; no value is read."""
    return sum(1 for k in credential_names() if owner.owns_directly(k))


def purge_direct(owner: SecretOwner) -> int:
    """Delete *owner*'s own fields' secrets and none nested under its prefix: clearing an app's
    first account leaves its capabilities' keys, which sit under the same prefix (#3842)."""
    doomed = [k for k in credential_names() if owner.owns_directly(k)]
    for key in doomed:
        delete_credential(key)
    return len(doomed)


def purge(prefixes: Iterable[str]) -> int:
    """Delete every stored secret under ``prefixes`` — an uninstalled app, a deleted record."""
    wanted = tuple(prefixes)
    doomed = [k for k in credential_names() if k.startswith(wanted)]
    for key in doomed:
        delete_credential(key)
    return len(doomed)


# ── core config.json providers[] ────────────────────────────────────────────


def store_provider_options(
    name: str, ptype: str, options: Mapping[str, Any], previous: Mapping[str, Any] | None = None
) -> dict[str, Any]:
    """:func:`store` for one ``config.json`` ``providers[]`` record's ``options``."""
    return store(
        options,
        owner=provider_owner(name),
        declared=declared_provider_type_fields(ptype),
        previous=previous,
        refuse_logins=False,
    )


def resolve_provider_records(records: Any) -> list[dict[str, Any]]:
    """``config.json`` ``providers[]`` records with their ``options`` in LOGICAL form.

    For the readers that hand a record's options to something that uses them (a catalog, a
    media adapter, an app's scanner). Records are copied, never mutated in place: a caller that
    later writes the document must write the STORED form it read. A record whose options name
    another owner's credential is left out — it cannot be used, and :func:`resolve` has logged
    why — rather than costing every other record its discovery.
    """
    out: list[dict[str, Any]] = []
    for record in records if isinstance(records, list) else []:
        if not isinstance(record, dict):
            continue
        copy = dict(record)
        if isinstance(record.get("options"), dict):
            owner = provider_owner(str(record.get("name") or ""))
            try:
                copy["options"] = resolve(record["options"], owner=owner)
            except ForeignSecretReference:
                continue
        out.append(copy)
    return out


# ── MCP server specs: mcp.json and the agent config ─────────────────────────
#
# An MCP server's ``env`` block (and a remote server's ``headers``) is where its API key goes.
# Both documents that hold server specs — ``mcp.json``, the store the native client spawns from,
# and ``agents/personalclaw.json``, which the rebuild copies every spec into — keep references;
# every path that adds or changes a server writes through :func:`write_mcp_document`, and the
# three places a server is started (``mcp_client``, the discovery probe, the rebuild's command
# lookup) resolve at that moment.
#
# **Which values are secret: every one, unless the server marks a variable plain.** A server's
# environment is free-form, and its secrets have no naming convention a rule could rely on:
# ``DATABASE_URL`` carries a password, ``NOTION_INTEGRATION`` is a token, ``GH_PAT`` matches no
# credential noun. A name rule that misses leaves the secret in plaintext in every export, silently;
# storing a value that was not secret costs only that it stays on this machine. So every value is
# stored, except a variable named in the spec's ``plainEnv`` list (the Add form's "Other variables"
# field), which stays inline and travels with an export — unless its name is credential-shaped,
# which no marking overrides. Header values are always stored: headers are how a remote server
# authenticates, and nothing in the product writes a plain one.
#
# **A credential in the arguments or the URL** (``--api-token=…``, ``--header "Authorization: …"``,
# ``https://user:pw@…``, ``?token=…``) is stored too, each spot
# :mod:`personalclaw.mcp_argument_secrets` finds holding the reference in the argument or the URL
# as written around it. The arguments are what the server runs, so they cannot all be stored the
# way the environment is: only a spot that holds a credential by where it is, or by a format only
# credentials have. A home that has the definition and not the value — restored or synced onto a
# machine whose store never held it, since credentials never travel — starts nothing, and the
# server's error asks for the value (:class:`MissingSecretValue`).
#
# **Removing a server** goes through :func:`remove_mcp_servers`, and only through it: it takes the
# server out of both documents, so the second write finds its keys referenced nowhere and deletes
# them. A delete that reached one document left the other holding the server and its secrets.
#
# **Whose server it is.** An app's server is registered as ``{app}:{server}``
# (``apps.mcp_bridge``), so its env and headers resolve only that app's keys and its own; every
# other server is core's (a pack connector's ``{{secret:NAME}}`` into the vault included).

#: Spec key listing the ``env`` variables that stay inline — settings that are not secret.
MCP_PLAIN_ENV = "plainEnv"

#: The keys that DEFINE how a server is started — what the edit form writes as a whole, and what
#: the rebuild takes from ``mcp.json`` as a whole rather than merging into the agent config's copy.
#: A merge kept a key the edit had removed (cleared arguments, a deleted variable). Every other key
#: (``disabled``, ``disabledTools``, ``autoApprove``, ``cwd``) is state an edit leaves alone.
MCP_DEFINITION_KEYS = frozenset(
    {"command", "args", "env", MCP_PLAIN_ENV, "url", "headers", "type", "transport", "endpoint"}
)

#: Spec key holding a remote server's OAuth sign-in (:mod:`personalclaw.mcp_oauth`): what the
#: grant is for and who issued it, in the clear, and ``{{secret:…}}`` references to its tokens and
#: client secret, stored under the server's own sign-in owner (:func:`mcp_sign_in_owner`). Not
#: ``oauth``: Claude Code writes that key with a meaning of its own (a client id and a fixed
#: callback port), and a spec is copied between the two tools in both directions.
#:
#: It is state, not definition: an edit that keeps the server's URL keeps the sign-in, and an app
#: that registers its servers again at every start does not sign its owner out. The rebuild takes it
#: from ``mcp.json`` as it is there, present or absent, so a sign-out reaches the agent config's
#: copy too. Its references are never resolved into a spec: the connection reads the tokens from the
#: store at every request, because a refresh replaces them while the connection stays open.
MCP_SIGN_IN = "signIn"

_MCP_OWNED_PREFIX = f"{OWNED_KEY_PREFIX}MCP_"
_MCP_PARTS = {"env": "ENV", "headers": "HDR"}
_MCP_SIGN_IN_PART = "OAUTH"
_MCP_COMMAND_LINE_PART = "ARG"


class MissingSecretValue(ValueError):
    """A server's arguments or URL refer to a credential this machine's store does not hold.

    The home was restored or synced onto this machine, and credentials never travel: the
    definition came, its values did not. Nothing is started, and the message asks for each value
    by where it goes (``mcp_argument_secrets.described``), never by a value.
    """

    def __init__(self, server: str, missing: Iterable[str], *, in_address: bool) -> None:
        from personalclaw.apps.secret_fields import SECRET_MASK

        self.server = server
        self.missing = tuple(missing)
        named = ", ".join(self.missing[:-1]) + " and " if len(self.missing) > 1 else ""
        how = (
            "type its URL in full, the credential included"
            if in_address
            else f"type the value in place of {SECRET_MASK}"
        )
        super().__init__(
            f"{server} needs {named}{self.missing[-1]}, which is not saved on this machine, so it "
            f"was not started. Edit it on the Tools page and {how}."
        )


@dataclass(frozen=True)
class _ExactNameOwner(SecretOwner):
    """An owner whose field names are case-sensitive and unbounded — environment variables and
    headers. ``API_KEY`` and ``api_key`` are two variables, and two long names can share their
    first 32 characters, so the key carries a digest of the exact name as well as its segment."""

    def key(self, field_name: str) -> str:
        return f"{self.prefix}{_segment(field_name, 32)}_{_digest(field_name)}"


def mcp_server_prefix(server: str) -> str:
    """Every key an MCP server's secrets are stored under starts with this."""
    return f"{_MCP_OWNED_PREFIX}{_segment(server, 32)}_{_digest(server)}__"


def _mcp_owner(server: str, part: str) -> SecretOwner:
    from personalclaw.apps.mcp_bridge import server_app

    return _ExactNameOwner(
        f"{mcp_server_prefix(server)}{_MCP_PARTS[part]}__", app=server_app(server)
    )


def mcp_sign_in_owner(server: str) -> SecretOwner:
    """Whose keys server ``server``'s OAuth sign-in (:data:`MCP_SIGN_IN`) is stored under: the
    server's own, beside its ``env`` and ``headers``, so removing the server deletes them with the
    rest, and an app's server resolves only that app's keys."""
    from personalclaw.apps.mcp_bridge import server_app

    return _ExactNameOwner(
        f"{mcp_server_prefix(server)}{_MCP_SIGN_IN_PART}__", app=server_app(server)
    )


def _mcp_command_line_owner(server: str) -> SecretOwner:
    """Whose keys the credentials in server ``server``'s arguments and URL are stored under: the
    server's own, beside its ``env`` and ``headers``."""
    from personalclaw.apps.mcp_bridge import server_app

    return _ExactNameOwner(
        f"{mcp_server_prefix(server)}{_MCP_COMMAND_LINE_PART}__", app=server_app(server)
    )


def _command_line(spec: Mapping[str, Any]) -> list[tuple[str, int, str, tuple[Any, ...]]]:
    """``(field, index, text, spots)`` for each argument of *spec*, and its URL, that holds a
    credential spot (:mod:`personalclaw.mcp_argument_secrets`). ``index`` is the argument's, and
    ``-1`` for the URL. An argument that is not a string holds none."""
    from personalclaw.mcp_argument_secrets import address_spots, argument_spots

    found: list[tuple[str, int, str, tuple[Any, ...]]] = []
    args = spec.get("args")
    if isinstance(args, list):
        texts = [a if isinstance(a, str) else str(a) for a in args]
        for index, spots in enumerate(argument_spots(texts)):
            if spots and isinstance(args[index], str):
                found.append(("args", index, texts[index], spots))
    url = spec.get("url")
    if isinstance(url, str) and url:
        spots = address_spots(url)
        if spots:
            found.append(("url", -1, url, spots))
    return found


def _with_command_line(spec: Mapping[str, Any], texts: Mapping[tuple[str, int], str]) -> dict:
    """*spec* with the arguments and the URL in *texts*, keyed as :func:`_command_line` lists
    them."""
    out = dict(spec)
    if any(field == "args" for field, _index in texts):
        args = list(spec.get("args") or [])
        for (field, index), text in texts.items():
            if field == "args":
                args[index] = text
        out["args"] = args
    if ("url", -1) in texts:
        out["url"] = texts[("url", -1)]
    return out


def _command_line_refs(spec: Mapping[str, Any]) -> dict[str, str]:
    """Every reference a credential spot of *spec* holds, by what the spot is, in words (a second
    spot of the same words is numbered): what a refusal names, never a value."""
    from personalclaw.mcp_argument_secrets import described

    refs: dict[str, str] = {}
    for _field, _index, text, spots in _command_line(spec):
        for spot in spots:
            value = text[spot.start : spot.end]
            if ref_key(value) is None:
                continue
            what = name = described(spot)
            n = 2
            while name in refs:
                name, n = f"{what} ({n})", n + 1
            refs[name] = value
    return refs


def _store_command_line(server: str, spec: Mapping[str, Any]) -> dict[str, Any]:
    """*spec* with each credential in its arguments and URL saved under a key the server owns,
    the spot holding the reference. A spot that holds a reference already is left as it is (one
    to another owner's key is refused where the server starts), and one no credential can hold
    stays as written, and is logged. The key is the spot's own (what it is, and which of its kind),
    so storing the same definition again re-uses it, and a value typed over the mask replaces it."""
    from personalclaw.mcp_argument_secrets import replaced

    found = _command_line(spec)
    if not found:
        return dict(spec)
    owner = _mcp_command_line_owner(server)
    taken = {
        key
        for _f, _i, text, spots in found
        for s in spots
        if (key := ref_key(text[s.start : s.end]))
    }

    def mint(label: str) -> str:
        n = 0
        while (key := owner.key(f"{label}#{n}")) in taken:
            n += 1
        taken.add(key)
        return key

    texts: dict[tuple[str, int], str] = {}
    for field, index, text, spots in found:

        def kept(spot: Any, value: str, field: str = field) -> str:
            held = value.strip()
            if not held or ref_key(held) is not None:
                return value
            if _UNSTORABLE_CHAR in held or _is_display_mask(held):
                logger.warning(
                    "MCP server %r: a credential in its %s cannot be stored (%s); it stays in the "
                    "file",
                    server,
                    field,
                    _unstorable_reason(held),
                )
                return value
            key = mint(f"{field}:{spot.kind}:{spot.name}")
            save_credential(key, held)
            if get_credential(key) != held:
                raise OSError(
                    f"the credential store did not keep a value of {field}; nothing was written"
                )
            start = len(value) - len(value.lstrip())
            return f"{value[:start]}{make_ref(key)}{value[start + len(held):]}"

        texts[(field, index)] = replaced(text, spots, kept)
    return _with_command_line(spec, texts)


def resolve_mcp_command_line(server: str, spec: Mapping[str, Any]) -> dict[str, Any]:
    """*spec* with the arguments and URL server ``server`` is started with: each reference a
    credential spot holds replaced by the stored value, for the moment it starts, never for a file.

    Resolves only keys the server's owner holds: a reference to another owner's raises
    :class:`ForeignSecretReference` before any value is read. A reference the store cannot answer
    raises :class:`MissingSecretValue`: an argument with its credential missing would start the
    server to fail it, or send another one in its place.
    """
    from personalclaw.mcp_argument_secrets import described, replaced

    found = _command_line(spec)
    if not found:
        return dict(spec)
    _refuse_foreign(
        _command_line_refs(spec),
        _mcp_command_line_owner(server),
        operation="secrets.resolve",
        advise=False,
    )
    missing: list[tuple[str, str]] = []
    texts: dict[tuple[str, int], str] = {}
    for field, index, text, spots in found:

        def real(spot: Any, value: str, field: str = field) -> str:
            key = ref_key(value)
            if key is None:
                return value
            stored = get_credential(key)
            if not stored:
                missing.append((field, described(spot)))
                return value
            start = len(value) - len(value.lstrip())
            return f"{value[:start]}{stored}{value[start + len(value.strip()):]}"

        texts[(field, index)] = replaced(text, spots, real)
    if missing:
        raise MissingSecretValue(
            server,
            list(dict.fromkeys(what for _field, what in missing)),
            in_address=all(field == "url" for field, _what in missing),
        )
    return _with_command_line(spec, texts)


def resolve_mcp_sign_in_value(server: str, value: Any) -> str:
    """One value of server ``server``'s sign-in, read from the store at the moment it is used.

    Only a reference to a key the server's owner holds is read: another owner's raises
    :class:`ForeignSecretReference` before any value is. Anything that is not a reference reads as
    ``""`` — a token typed into the file by hand is never sent anywhere, since only the sign-in
    itself writes these values, and always as references.
    """
    _refuse_foreign(
        {MCP_SIGN_IN: value}, mcp_sign_in_owner(server), operation="secrets.resolve", advise=False
    )
    key = ref_key(value)
    return get_credential(key) if key is not None else ""


def plain_env_names(spec: Mapping[str, Any]) -> set[str]:
    """The ``env`` variables ``spec`` marks plain."""
    listed = spec.get(MCP_PLAIN_ENV)
    return {n for n in listed if isinstance(n, str)} if isinstance(listed, list) else set()


def _unstorable(value: Any) -> bool:
    return (
        isinstance(value, str)
        and ref_key(value) is None
        and (_UNSTORABLE_CHAR in value or _is_display_mask(value))
    )


def check_mcp_spec(server: str, spec: Mapping[str, Any]) -> None:
    """Raise what :func:`store_mcp_spec` refuses when ``strict``, storing and reading nothing: a
    value no credential can hold (:class:`ValueError`), or a reference to a key another owner
    holds (:class:`ForeignSecretReference`). A form checks this before it asks its owner anything,
    so the question is never put about a save that would then be refused."""
    for part in _MCP_PARTS:
        values = spec.get(part)
        if not isinstance(values, Mapping):
            continue
        for name, value in values.items():
            if _unstorable(value):
                raise ValueError(_unstorable_message(name, value))
        _refuse_foreign(values, _mcp_owner(server, part), operation="secrets.store", advise=True)
    _refuse_foreign(
        _command_line_refs(spec),
        _mcp_command_line_owner(server),
        operation="secrets.store",
        advise=True,
    )


def store_mcp_spec(server: str, spec: Mapping[str, Any], *, strict: bool) -> dict[str, Any]:
    """The STORED form of one MCP server spec: each ``env`` value (bar the plain ones), each
    ``headers`` value and each credential in its arguments and URL (:func:`_store_command_line`)
    saved under a key the server owns, the field or the spot holding the reference.

    ``strict`` is for a value a user is typing now: one no credential can hold (a NUL character)
    raises :class:`ValueError`, and a reference to a key another owner holds raises
    :class:`ForeignSecretReference`, with nothing stored, so the caller can refuse it. Otherwise
    that value is left as it is and logged: the write chokepoint and the boot move must never
    drop a server, or the rest of its secrets, over one value they cannot move — a foreign
    reference left in place is refused where the server is started. A multi-line value is
    stored like any other.
    """
    if strict:
        # Refused BEFORE anything is stored: a refusal halfway through would leave the values
        # it had already saved in the store with no file referencing them.
        check_mcp_spec(server, spec)
    out = dict(spec)
    for part in _MCP_PARTS:
        values = spec.get(part)
        if not isinstance(values, Mapping) or not values:
            continue
        owner = _mcp_owner(server, part)
        movable = dict(values)
        inline: dict[str, Any] = {}
        for name in [n for n, v in movable.items() if _unstorable(v)]:
            inline[name] = movable.pop(name)
            logger.warning(
                "MCP server %r: %s %s cannot be stored (%s); it stays in the file",
                server,
                part,
                name,
                _unstorable_reason(inline[name]),
            )
        for name in [n for n, v in movable.items() if (k := ref_key(v)) and not owner.holds(k)]:
            inline[name] = movable.pop(name)
            logger.warning(
                "MCP server %r: %s %s names a credential that belongs to a different owner; "
                "it stays in the file and is refused when the server starts",
                server,
                part,
                name,
            )
        plain = plain_env_names(spec) if part == "env" else set()
        stored = _move_into_store(
            movable,
            owner=owner,
            declared=[n for n in movable if n not in plain],
            previous=None,
        )
        out[part] = {n: inline[n] if n in inline else stored[n] for n in values}
    return _store_command_line(server, out)


def resolve_mcp_values(server: str, part: str, values: Mapping[str, Any] | None) -> dict[str, Any]:
    """Server ``server``'s ``env`` or ``headers`` map (``part``) in LOGICAL form, for the moment
    it is started. Resolves only keys the server's owner holds: a reference to another owner's
    raises :class:`ForeignSecretReference` before any value is read."""
    _refuse_foreign(
        values or {}, _mcp_owner(server, part), operation="secrets.resolve", advise=False
    )
    out: dict[str, Any] = {}
    for name, value in (values or {}).items():
        key = ref_key(value)
        if key is None:
            out[name] = value
            continue
        # A reference the store cannot answer is DROPPED, not passed on as ``""``: the child then
        # inherits the gateway's own variable of that name, if any, exactly as it would had the
        # spec never named it — and never receives the placeholder as though it were a token.
        real = get_credential(key)
        if real:
            out[name] = real
    return out


def resolve_mcp_spec(server: str, spec: Mapping[str, Any]) -> dict[str, Any]:
    """The LOGICAL form of server ``server``'s spec — for the moment it is started, never for a
    file. ``plainEnv`` is dropped: it describes the stored form and means nothing to a child.
    The sign-in (:data:`MCP_SIGN_IN`) keeps its references: the connection reads its tokens at
    each request. Raises :class:`ForeignSecretReference` as :func:`resolve_mcp_values` does, and
    :class:`MissingSecretValue` as :func:`resolve_mcp_command_line` does."""
    out = {k: v for k, v in spec.items() if k != MCP_PLAIN_ENV}
    for part in _MCP_PARTS:
        values = spec.get(part)
        if isinstance(values, Mapping):
            out[part] = resolve_mcp_values(server, part, values)
    return resolve_mcp_command_line(server, out)


def mcp_env_view(spec: Mapping[str, Any]) -> list[dict[str, Any]]:
    """A server's ``env`` as the edit form reads it: each variable's name, whether it stays in the
    file (``plain``), a plain one's value, and for a stored one only whether a value is saved.

    A stored value is never read: presence comes from the store's key NAMES, as in
    :func:`owned_field_names`, so no call here can carry a secret to the browser. A variable marked
    plain whose name is credential-shaped was stored anyway, and reads as stored.
    """
    values = spec.get("env")
    if not isinstance(values, Mapping):
        return []
    held = set(credential_names())
    plain = plain_env_names(spec)
    view: list[dict[str, Any]] = []
    for name, value in values.items():
        key = ref_key(value)
        if key is None and name in plain:
            view.append({"name": name, "plain": True, "value": "" if value is None else str(value)})
        else:
            present = key in held if key is not None else value not in (None, "")
            view.append({"name": name, "plain": False, "hasValue": present})
    return view


def mcp_headers_view(spec: Mapping[str, Any]) -> list[dict[str, Any]]:
    """A remote server's ``headers`` as the edit form reads them: each header's name and whether a
    value is saved for it. Every header value is stored (see above), so none is ever read here —
    presence comes from the store's key names, as in :func:`mcp_env_view`."""
    values = spec.get("headers")
    if not isinstance(values, Mapping):
        return []
    held = set(credential_names())
    view: list[dict[str, Any]] = []
    for name, value in values.items():
        key = ref_key(value)
        present = key in held if key is not None else value not in (None, "")
        view.append({"name": name, "hasValue": present})
    return view


def remove_mcp_servers(names: Iterable[str], *, keep_allowed: bool = False) -> list[str]:
    """THE delete for MCP servers: out of both documents, and every value they own deleted.

    Each server leaves ``mcp.json`` and the agent config — its spec, and the ``@name`` references
    in ``tools``/``allowedTools`` — through :func:`write_mcp_document`, whose
    delete-when-unreferenced then drops its credential-store keys: the first write keeps them
    (the other document still references them), the second deletes them. Another tool's own
    config (Claude Code's) is never touched. The owner's yes to each one it removed goes with it
    (`mcp_grants`), and so does her trust in its read-only labels (`mcp_read_only_trust`), so a
    server added again under the name is asked about again — unless *keep_allowed*, for an app
    that is switched off or updated rather than removed: its servers come back under the same
    names, and one that still runs what the owner allowed needs no second yes (a tool it lists
    differently is still asked about, since the trust is sealed to each tool). Returns the names
    either document held.
    """
    from personalclaw import mcp_grants, mcp_read_only_trust

    wanted = {str(n) for n in names}
    tool_refs = {f"@{n}" for n in wanted}
    removed: set[str] = set()
    for path in mcp_documents():
        doc = _read_json(path)
        if not isinstance(doc, dict):
            continue
        changed = False
        servers = doc.get("mcpServers")
        if isinstance(servers, dict):
            for name in sorted(wanted & set(servers)):
                del servers[name]
                removed.add(name)
                changed = True
        for list_key in ("tools", "allowedTools"):
            listed = doc.get(list_key)
            if isinstance(listed, list) and any(t in tool_refs for t in listed):
                doc[list_key] = [t for t in listed if t not in tool_refs]
                changed = True
        if changed:
            write_mcp_document(path, doc)
    if not keep_allowed:
        for name in removed:
            mcp_grants.revoke(name)
            mcp_read_only_trust.forget(name)
    return sorted(removed)


def remove_mcp_sign_in(server: str) -> bool:
    """Sign server ``server`` out: its :data:`MCP_SIGN_IN` leaves both documents, through
    :func:`write_mcp_document`, whose delete-when-unreferenced then drops the tokens and client
    secret it stored (the second write deletes them). True when either document had one."""
    removed = False
    for path in mcp_documents():
        doc = _read_json(path)
        servers = doc.get("mcpServers") if isinstance(doc, dict) else None
        spec = servers.get(server) if isinstance(servers, dict) else None
        if isinstance(spec, dict) and MCP_SIGN_IN in spec:
            del spec[MCP_SIGN_IN]
            write_mcp_document(path, doc)
            removed = True
    return removed


#: The sign-in's keys that name its client: the app the authorization server issues tokens to.
_MCP_SIGN_IN_CLIENT = ("clientId", "clientSecret", "tokenAuthMethod")
#: Set on a sign-in whose client ID the owner typed and its authorization server stopped accepting.
MCP_SIGN_IN_CLIENT_REFUSED = "clientRefused"


def refuse_mcp_sign_in_client(server: str, client_id: str) -> bool:
    """Record that server ``server``'s authorization server no longer knows the client its sign-in
    names (``invalid_client``), in both documents, through :func:`write_mcp_document`.

    A registration PersonalClaw made is dropped, its client secret with it (the write deletes the
    value it no longer references), so the next sign-in registers again. A client ID the owner
    typed is kept and marked :data:`MCP_SIGN_IN_CLIENT_REFUSED`, so the next sign-in asks for a
    new one rather than sending it again. Only a sign-in that still names ``client_id`` is
    changed: one a newer sign-in replaced is left as it is. True when either document changed.

    A read, then a write: the caller holds ``mcp.lock``, the lock the dashboard edits the
    documents under (``mcp_oauth.drop_refused_client``), so neither writes back a document the
    other has just changed."""
    changed = False
    for path in mcp_documents():
        doc = _read_json(path)
        servers = doc.get("mcpServers") if isinstance(doc, dict) else None
        spec = servers.get(server) if isinstance(servers, dict) else None
        grant = spec.get(MCP_SIGN_IN) if isinstance(spec, dict) else None
        if not isinstance(grant, dict) or not client_id or grant.get("clientId") != client_id:
            continue
        if grant.get("registered"):
            for key in _MCP_SIGN_IN_CLIENT:
                grant.pop(key, None)
        else:
            grant[MCP_SIGN_IN_CLIENT_REFUSED] = True
        write_mcp_document(path, doc)
        changed = True
    return changed


def foreign_mcp_spec(server: str, spec: Mapping[str, Any], *, with_secrets: bool) -> dict[str, Any]:
    """Server ``server``'s spec for ANOTHER tool's config file (Claude Code's), which cannot
    read this store.

    ``with_secrets`` is the user putting a server into that tool's scope on purpose: the values
    go with it, in the only form that tool reads — resolved against the server's own owner, so
    :class:`ForeignSecretReference` as for a start. Without it — a copy nobody asked for —
    every stored value is left out, and only the plain ones travel.

    The sign-in (:data:`MCP_SIGN_IN`) never goes: its tokens were issued to PersonalClaw, and that
    tool signs in to a server by itself.
    """
    if with_secrets:
        resolved = resolve_mcp_spec(server, spec)
        resolved.pop(MCP_SIGN_IN, None)
        return resolved
    from personalclaw.mcp_argument_secrets import replaced

    out = {k: v for k, v in spec.items() if k not in (MCP_PLAIN_ENV, MCP_SIGN_IN)}
    for part in _MCP_PARTS:
        values = spec.get(part)
        if isinstance(values, Mapping):
            out[part] = {n: v for n, v in values.items() if ref_key(v) is None}
    texts = {
        (field, index): replaced(text, spots, lambda _s, v: "" if ref_key(v) else v)
        for field, index, text, spots in _command_line(spec)
    }
    return _with_command_line(out, texts)


def _mcp_refs(doc: Any) -> set[str]:
    """Every owned MCP key a ``{"mcpServers": …}`` document references: its servers' ``env`` and
    ``headers`` values, the credentials in their arguments and URLs, and their sign-ins' tokens
    and client secrets."""
    servers = doc.get("mcpServers") if isinstance(doc, dict) else None
    keys: set[str] = set()
    for spec in servers.values() if isinstance(servers, dict) else ():
        if not isinstance(spec, dict):
            continue
        listed = [*_command_line_refs(spec).values()]
        for part in (*_MCP_PARTS, MCP_SIGN_IN):
            values = spec.get(part)
            listed.extend(values.values() if isinstance(values, dict) else ())
        for value in listed:
            key = ref_key(value)
            if key and key.startswith(_MCP_OWNED_PREFIX):
                keys.add(key)
    return keys


def mcp_documents() -> tuple[Path, Path]:
    """The two files that hold MCP server specs: ``mcp.json`` and the agent config."""
    from personalclaw.agent import AGENT_FILENAME, agents_dir
    from personalclaw.config.loader import config_dir

    return config_dir() / "mcp.json", agents_dir() / AGENT_FILENAME


def write_mcp_document(path: Path, data: dict[str, Any]) -> None:
    """Write ``mcp.json`` or the agent config with every server in STORED form.

    Every server in ``data`` has its secrets moved into the store before the file is written
    (``data`` is updated in place, so a caller reading it afterwards reads what reached the
    disk). A secret the write stopped referencing is then deleted — unless the OTHER document
    still references it: both files hold the same server under the same owned keys, and a
    removal lands in one of them first.
    """
    from personalclaw.atomic_write import atomic_json_write

    previous = _read_json(path)
    servers = data.get("mcpServers")
    if isinstance(servers, dict):
        for name, spec in servers.items():
            if isinstance(spec, dict):
                servers[name] = store_mcp_spec(str(name), spec, strict=False)
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_json_write(path, data)
    doomed = _mcp_refs(previous) - _mcp_refs(data)
    for other in mcp_documents():
        if doomed and other != path:
            doomed -= _mcp_refs(_read_json(other))
    for key in sorted(doomed):
        delete_credential(key)


# ── core config.json: the webhook token ─────────────────────────────────────

#: Secret-bearing sections of ``config.json`` and the fields each DECLARES secret (a
#: credential-shaped name in the section is caught too). ``hooks.webhook_token`` is the bearer
#: token ``POST /api/hooks/agent`` checks.
_CONFIG_SECRET_FIELDS: dict[str, tuple[str, ...]] = {"hooks": ("webhook_token",)}


def config_owner(section: str) -> SecretOwner:
    """A secret-bearing section of core ``config.json``. Core's."""
    return SecretOwner(f"{OWNED_KEY_PREFIX}CONFIG_{_segment(section, 32)}__", app=None)


def store_config_secrets(
    doc: dict[str, Any], previous: Mapping[str, Any] | None = None
) -> dict[str, Any]:
    """The STORED form of a whole ``config.json`` document, updated in place and returned.

    Called by the config transaction (``config.transactions``) on every write of the file, so
    ``AppConfig.save()``, the API handlers, the boot-time migration and the CLI's ``config set``
    / ``--file`` / ``unset`` / ``edit`` all store what they carry. The secret-bearing sections
    (``hooks``) and every ``providers[]`` record's ``options``: ``config get --reveal`` prints
    both with their values, so the documented ``--reveal`` → edit → ``config set --file`` loop
    hands them back in plaintext. A value typed into the file by hand is moved at the next boot
    (:func:`migrate_plaintext_secrets`).
    ``previous`` is the document on disk before the write, so a secret this write drops —
    ``config unset hooks.webhook_token`` — is deleted from the store. A whole-document writer, so
    it judges no reference: one naming another owner's key must not make every config save fail,
    and is refused where it is used.
    """
    for section, declared in _CONFIG_SECRET_FIELDS.items():
        before = previous.get(section) if isinstance(previous, Mapping) else None
        before = before if isinstance(before, Mapping) else None
        values = doc.get(section)
        if isinstance(values, dict):
            doc[section] = _move_into_store(
                values, owner=config_owner(section), declared=declared, previous=before
            )
        else:
            _delete_orphans(before, {}, config_owner(section))
    earlier = previous.get("providers") if isinstance(previous, Mapping) else None
    earlier_options = {
        str(r.get("name")): r.get("options")
        for r in (earlier if isinstance(earlier, list) else [])
        if isinstance(r, dict) and isinstance(r.get("options"), dict)
    }
    records = doc.get("providers")
    for record in records if isinstance(records, list) else []:
        if not isinstance(record, dict) or not isinstance(record.get("options"), dict):
            continue
        name = str(record.get("name") or "")
        if name:
            record["options"] = _move_into_store(
                record["options"],
                owner=provider_owner(name),
                declared=declared_provider_type_fields(str(record.get("type") or "")),
                previous=earlier_options.get(name),
            )
    return doc


def reveal_stored_values(doc: Any) -> tuple[Any, list[str]]:
    """``doc`` with every reference to a value PersonalClaw moved into the store replaced by the
    value — ``personalclaw config get --reveal``, the owner reading their own home.

    Returns the document and the paths (``hooks.webhook_token``, ``providers[0].options.api_key``)
    of references whose key the store no longer holds; those are left as they are, because an
    empty value would read as "not set". Only an OWNED key (``PCSECRET_…``) is resolved: a
    reference the owner typed to a Secrets-panel credential is theirs and stays one, so a revealed
    document written back with ``config set --file`` keeps it a reference. And only a key core
    holds: ``config.json`` is core's, so a reference in it to an app's key is not revealed — it
    stays the reference it is, refused where it is used, and the round trip cannot copy another
    owner's value into core's settings.
    """
    from personalclaw.config.credentials import is_owned_key

    missing: list[str] = []

    def walk(node: Any, path: str) -> Any:
        if isinstance(node, dict):
            return {k: walk(v, f"{path}.{k}" if path else str(k)) for k, v in node.items()}
        if isinstance(node, list):
            return [walk(v, f"{path}[{i}]") for i, v in enumerate(node)]
        key = ref_key(node)
        if key is None or not is_owned_key(key) or not _core_holds(key):
            return node
        value = get_credential(key)
        if not value:
            missing.append(path)
            return node
        return value

    return walk(doc, ""), missing


# ── the one-time move (gateway boot) ────────────────────────────────────────


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _read_app_owned_json(root: Path, *parts: str) -> Any:
    """``_read_json`` for a file inside a folder an APP writes (its ``data/``, or a parked
    copy of one) — never through a link it planted there, which would otherwise have this
    move copy the linked file's content into the app's folder and file its secrets under the
    app's name (:func:`personalclaw.apps.manager.read_app_owned_text`)."""
    from personalclaw.apps.manager import read_app_owned_text

    try:
        return json.loads(read_app_owned_text(root, *parts))
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        logger.warning("not moving secrets out of %s: %s", root.joinpath(*parts), exc)
        return None


def _write_json(path: Path, data: Any) -> None:
    from personalclaw.atomic_write import atomic_write

    atomic_write(path, json.dumps(data, indent=2) + "\n", fsync=True)


def _point_at(values: Mapping[str, Any], fields: Iterable[str], owner: SecretOwner) -> dict:
    """``values`` with each plaintext secret in ``fields`` replaced by a reference to the key
    ``owner`` keeps it under — WITHOUT storing the plaintext (see ``point_only``)."""
    moved = dict(values)
    for field_name in fields:
        value = moved.get(field_name)
        if isinstance(value, str) and value.strip() and ref_key(value) is None:
            moved[field_name] = make_ref(owner.key(field_name))
    return moved


def _point_config_backup(path: Path) -> bool:
    """``config.json.bak``: each plaintext secret replaced by a reference to the LIVE record's key,
    without storing the backup's value — a backup can hold an older key, and storing it would
    overwrite a rotation."""
    doc = _read_json(path)
    if not isinstance(doc, dict) or not _move_config_secrets(doc, point_only=True):
        return False
    _write_json(path, doc)
    return True


def _move_live_config(path: Path) -> bool:
    """:func:`_move_config_secrets` for the live ``config.json``, inside the config transaction.

    The gateway moves these at boot, and a CLI in another terminal can be writing the file at the
    same moment: outside the transaction, whichever wrote second put the other's change back. A
    file that cannot be read is left alone — the loader reports it, and nothing here can move a
    secret out of a document it cannot parse."""
    from personalclaw.config.loader import ConfigPreserveError
    from personalclaw.config.transactions import mutate_config

    try:
        return mutate_config(lambda doc: _move_config_secrets(doc, point_only=False), path=path)
    except ConfigPreserveError:
        return False


def _move_config_secrets(doc: dict[str, Any], *, point_only: bool) -> bool:
    """Move ``providers[].options`` and the secret-bearing sections (``hooks``) of one config
    document into the store, in place — or, ``point_only``, only point them at the key the live
    record keeps them under (:func:`_point_config_backup`). ``True`` when anything changed."""
    changed = False
    for section, declared in _CONFIG_SECRET_FIELDS.items():
        values = doc.get(section)
        if not isinstance(values, dict):
            continue
        owner = config_owner(section)
        if point_only:
            moved = _point_at(values, secret_fields(values, declared), owner)
        else:
            moved = _move_into_store(values, owner=owner, declared=declared, previous=None)
        if moved != values:
            doc[section] = moved
            changed = True
    records = doc.get("providers")
    for record in records if isinstance(records, list) else []:
        if not isinstance(record, dict) or not isinstance(record.get("options"), dict):
            continue
        name = str(record.get("name") or "")
        if not name:
            continue
        options = record["options"]
        if point_only:
            fields = secret_fields(options, declared_provider_type_fields(str(record.get("type"))))
            moved = _point_at(options, fields, provider_owner(name))
        else:
            moved = _move_into_store(
                options,
                owner=provider_owner(name),
                declared=declared_provider_type_fields(str(record.get("type") or "")),
                previous=options,
            )
        if moved != options:
            record["options"] = moved
            changed = True
    return changed


def _move_app_settings(path: Path, app: str) -> bool:
    data = _read_app_owned_json(path.parent.parent, "data", path.name)
    if not isinstance(data, dict):
        return False
    moved = _move_into_store(
        data, owner=app_owner(app), declared=declared_app_fields(app), previous=data
    )
    if moved == data:
        return False
    _write_json(path, moved)
    return True


def _strip_parked_settings(path: Path) -> bool:
    """A keep-data copy of an UNINSTALLED app: its secrets are dropped, not moved. Uninstall
    removes an app's secrets; these were parked by a release that did not."""
    data = _read_app_owned_json(path.parent, path.name)
    if not isinstance(data, dict):
        return False
    doomed = [
        name
        for name in secret_fields(data)
        if isinstance(data.get(name), str) and data[name] and ref_key(data[name]) is None
    ]
    if not doomed:
        return False
    for name in doomed:
        del data[name]
    _write_json(path, data)
    return True


def _move_instance_record(path: Path, app: str) -> bool:
    record = _read_json(path)
    if not isinstance(record, dict) or not isinstance(record.get("config"), dict):
        return False
    config = record["config"]
    owner = instance_owner(app, str(record.get("id") or path.stem))
    moved = _move_into_store(
        config, owner=owner, declared=declared_app_fields(app), previous=config
    )
    if moved == config:
        return False
    record["config"] = moved
    _write_json(path, record)
    return True


def _point_mcp_at_live(spec: dict[str, Any], live: Any) -> dict[str, Any]:
    """The agent config's copy of a server ``mcp.json`` also defines: each plaintext value in it
    is pointed at ``mcp.json``'s key for that variable instead of being stored. The rebuild lays
    ``mcp.json``'s spec over this copy, so ``mcp.json`` holds the value that is live — storing the
    copy's (possibly older) value under the same key would overwrite it. Its arguments and URL are
    ``mcp.json``'s as they are: the rebuild takes them whole (``MCP_DEFINITION_KEYS``), and their
    keys are named by where each value sits, which an older copy's can share."""
    if not isinstance(live, Mapping):
        return spec
    out = dict(spec)
    for field in ("args", "url"):
        if field in spec and field in live:
            out[field] = live[field]
    for part in _MCP_PARTS:
        mine, theirs = spec.get(part), live.get(part)
        if isinstance(mine, Mapping) and isinstance(theirs, Mapping):
            out[part] = {
                name: (
                    theirs[name]
                    if isinstance(value, str)
                    and ref_key(value) is None
                    and ref_key(theirs.get(name))
                    else value
                )
                for name, value in mine.items()
            }
    return out


def _move_mcp_document(path: Path, live: Path | None) -> bool:
    """Every server spec in ``mcp.json`` or the agent config (``live``: the ``mcp.json`` whose
    keys the agent config's copies point at)."""
    doc = _read_json(path)
    servers = doc.get("mcpServers") if isinstance(doc, dict) else None
    if not isinstance(servers, dict):
        return False
    live_doc = _read_json(live) if live is not None else None
    live_servers = live_doc.get("mcpServers") if isinstance(live_doc, dict) else None
    from personalclaw import mcp_grants

    changed = False
    for name, spec in servers.items():
        if not isinstance(spec, dict):
            continue
        twin = live_servers.get(name) if isinstance(live_servers, dict) else None
        moved = store_mcp_spec(str(name), _point_mcp_at_live(spec, twin), strict=False)
        try:
            mcp_grants.carry_over(
                mcp_grants.server_of(str(name), spec), mcp_grants.server_of(str(name), moved)
            )
        except Exception:  # noqa: BLE001 — a yes that cannot be kept must not stop the move
            logger.warning("could not keep the owner's yes to MCP server %r", name, exc_info=True)
        if moved != spec:
            servers[name] = moved
            changed = True
    if changed:
        _write_json(path, doc)
    return changed


def migrate_plaintext_secrets() -> list[str]:
    """Move every plaintext secret an earlier release left in a settings file into the store.

    Called once at gateway boot, after extensions load (so every app's declared fields are
    known) and before the provider registry reads ``config.json``. Returns the home-relative
    paths it rewrote. Idempotent — a file with nothing to move is not written — and fail-safe
    per file: an error leaves that file exactly as it was and is logged; the key it holds keeps
    working in plaintext until the next boot retries, because a move that half-happened must not
    cost the user a key they typed. A file it rewrites is 0600 in a 0700 directory, through
    ``atomic_write``; a file it does not rewrite keeps its mode — permissions change on the
    write path only.
    """
    from personalclaw.apps.manager import apps_dir
    from personalclaw.config.loader import config_dir

    home = config_dir()
    mcp_json, agent_config = mcp_documents()
    steps: list[tuple[Path, Any]] = [
        (home / "config.json", _move_live_config),
        (home / "config.json.bak", _point_config_backup),
        # `mcp.json` first: the agent config's copies point at the keys it stores.
        (mcp_json, lambda p: _move_mcp_document(p, live=None)),
        (agent_config, lambda p: _move_mcp_document(p, live=mcp_json)),
    ]
    apps = apps_dir()
    if apps.is_dir():
        for settings in sorted(apps.glob("*/data/config.json")):
            app = settings.parent.parent.name
            if not app.startswith("."):
                steps.append((settings, lambda p, a=app: _move_app_settings(p, a)))
        # A keep-data uninstall parks the app's `data/` AS `apps/.<app>.data`.
        for parked in sorted(apps.glob(".*.data/config.json")):
            steps.append((parked, _strip_parked_settings))
    extensions = home / "extensions"
    if extensions.is_dir():
        for record in sorted(extensions.glob("*/instances/*.json")):
            app = record.parent.parent.name
            steps.append((record, lambda p, a=app: _move_instance_record(p, a)))
    return move_files(steps)


def move_files(steps: Iterable[tuple[Path, Callable[[Path], bool]]]) -> list[str]:
    """Run each ``(path, step)`` of a boot move on its file, once a file, and return the
    home-relative paths it rewrote: the loop :func:`migrate_plaintext_secrets` runs, for a move
    that lives above the store (an automation's held settings, ``triggers.held_secrets``).

    Fail-safe per file: a step that raises leaves its file as it was and is logged, and the others
    still run, so one unreadable record never blocks the rest or the boot. A file that is not
    there is skipped."""
    from personalclaw.config.loader import config_dir

    home = config_dir()
    rewritten: list[str] = []
    seen: set[Path] = set()
    for path, step in steps:
        if path in seen or not path.is_file():
            continue
        seen.add(path)
        try:
            if step(path):
                rewritten.append(str(path.relative_to(home)))
        except Exception:  # noqa: BLE001 — one unreadable record must not block the others
            logger.warning(
                "could not move the secrets out of %s; it is unchanged", path, exc_info=True
            )
    if rewritten:
        logger.info("Moved plaintext secrets into the credential store: %s", ", ".join(rewritten))
    return rewritten
