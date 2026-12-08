"""An app's sign-in to a service, as its manifest declares it (#3862): ``settings.signIn``.

An app that connects to a service (mail, a calendar, a code host) declares how its account signs
in there, instead of asking for a pasted token: the service's authorize and token addresses, the
scopes it asks for, and the features those scopes serve, so consent can be asked by what the app
does rather than by raw scope. The sign-in itself runs on PersonalClaw's one OAuth client
(``personalclaw.oauth_client``); this module is what the manifest says, and
:func:`sign_in_refusals` is ``AppManifest.validate``'s part for it.

```json
"settings": {
  "type": "object",
  "properties": {"...": {}},
  "signIn": {
    "authorizeUrl": "https://accounts.example.com/authorize",
    "tokenUrl": "https://accounts.example.com/token",
    "revokeUrl": "https://accounts.example.com/revoke",
    "deviceUrl": "https://accounts.example.com/device",
    "setupUrl": "https://console.example.com/apps",
    "issuer": "https://accounts.example.com",
    "when": "first_use",
    "scopes": ["mail.read"],
    "features": {
      "read-mail": {"label": "Read your mail", "scopes": ["mail.read"], "effect": "read"}
    },
    "implies": {"mail.modify": ["mail.read"]}
  }
}
```

Every address is HTTPS, except one on this machine (a service under development), which never
leaves it. ``issuer``, when given, is the authorization server an answer must name (RFC 9207). An
app that declares a sign-in lists ``account-sign-in`` in ``requiresCoreFeatures``, so a core that
cannot sign an app in refuses it rather than running it signed out.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from personalclaw.oauth_client import is_loopback_host

if TYPE_CHECKING:
    from personalclaw.apps.manifest import AppManifest

#: The core feature an app that declares a sign-in requires.
ACCOUNT_SIGN_IN = "account-sign-in"

_URLS = ("authorizeUrl", "tokenUrl", "revokeUrl", "deviceUrl", "setupUrl", "issuer")
_REQUIRED_URLS = ("authorizeUrl", "tokenUrl")
_KEYS = frozenset({*_URLS, "when", "scopes", "features", "implies"})
WHEN = ("install", "first_use")
EFFECTS = ("read", "change", "send")
#: RFC 6749 §3.3's scope-token: printable ASCII but space, double quote and backslash.
_SCOPE = re.compile(r"[\x21\x23-\x5B\x5D-\x7E]+")
_FEATURE_ID = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")


@dataclass(frozen=True)
class SignInFeature:
    """One thing the app does with the account's sign-in, and the scopes it takes."""

    id: str
    label: str
    scopes: tuple[str, ...]
    effect: str


@dataclass(frozen=True)
class SignInDeclaration:
    authorize_url: str
    token_url: str
    revoke_url: str
    device_url: str
    setup_url: str
    issuer: str
    when: str
    scopes: tuple[str, ...]
    features: tuple[SignInFeature, ...]
    implies: dict[str, tuple[str, ...]]


def _block(manifest: AppManifest) -> Any:
    settings = manifest.settings if isinstance(manifest.settings, dict) else {}
    return settings.get("signIn")


def sign_in_declaration(manifest: AppManifest) -> SignInDeclaration | None:
    """The manifest's sign-in, or ``None`` when it declares none or declares one it may not (a
    manifest that validates has none of :func:`sign_in_refusals`)."""
    block = _block(manifest)
    if block is None or sign_in_refusals(manifest):
        return None
    features = block.get("features") or {}
    return SignInDeclaration(
        authorize_url=block["authorizeUrl"],
        token_url=block["tokenUrl"],
        revoke_url=block.get("revokeUrl", ""),
        device_url=block.get("deviceUrl", ""),
        setup_url=block.get("setupUrl", ""),
        issuer=block.get("issuer", ""),
        when=block.get("when", "first_use"),
        scopes=tuple(block.get("scopes") or ()),
        features=tuple(
            SignInFeature(fid, f["label"], tuple(f.get("scopes") or ()), f["effect"])
            for fid, f in features.items()
        ),
        implies={k: tuple(v) for k, v in (block.get("implies") or {}).items()},
    )


def _url_refusal(name: str, value: Any) -> str | None:
    where = f"settings.signIn.{name}"
    if not isinstance(value, str) or not value:
        return f"{where} must be an address"
    try:
        parts = urlsplit(value)
        host = parts.hostname
        parts.port  # noqa: B018 — reading it is the check: a port that is no number raises
    except ValueError:
        # A bracketed host that is no IP address, a port that is no number or out of range, a
        # netloc whose characters normalize into its separators: refused here, never raised.
        return f"{where} ({value}) is not an address"
    if not host:
        return f"{where} ({value}) names no host"
    if parts.username is not None or parts.password is not None:
        return (
            f"{where} ({value}) carries a user name or password, which a sign-in address never does"
        )
    if parts.scheme == "https":
        return None
    if parts.scheme == "http" and is_loopback_host(host):
        return None
    return f"{where} ({value}) is not an HTTPS address, and a sign-in is sent only over HTTPS"


def _scopes(where: str, value: Any, errors: list[str]) -> list[str]:
    if not isinstance(value, list) or not all(isinstance(s, str) for s in value):
        errors.append(f"{where} must be a list of scope names")
        return []
    bad = [s for s in value if not _SCOPE.fullmatch(s)]
    if bad:
        errors.append(f"{where} has {bad[0]!r}, which is not a scope name (RFC 6749 §3.3)")
    dupes = sorted({s for s in value if value.count(s) > 1})
    if dupes:
        errors.append(f"{where} lists {dupes[0]!r} more than once")
    return value


def sign_in_refusals(manifest: AppManifest) -> list[str]:
    """What the manifest's sign-in may not be, each naming the field; none when it declares none."""
    block = _block(manifest)
    if block is None:
        return []
    if not isinstance(block, dict):
        return ["settings.signIn must be an object"]
    errors: list[str] = []
    unknown = sorted(set(block) - _KEYS)
    if unknown:
        errors.append(f"settings.signIn has {unknown[0]!r}, which a sign-in does not declare")
    for name in _URLS:
        if name in block or name in _REQUIRED_URLS:
            if (problem := _url_refusal(name, block.get(name))) is not None:
                errors.append(problem)
    when = block.get("when", "first_use")
    if when not in WHEN:
        errors.append(f"settings.signIn.when must be one of {', '.join(WHEN)}, got {when!r}")
    scopes = _scopes("settings.signIn.scopes", block.get("scopes", []), errors)
    named: set[str] = set()
    features = block.get("features", {})
    if not isinstance(features, dict):
        errors.append("settings.signIn.features must be an object of features by id")
        features = {}
    for fid, feature in features.items():
        where = f"settings.signIn.features.{fid}"
        if not _FEATURE_ID.fullmatch(str(fid)):
            errors.append(f"{where}: a feature id is lowercase words joined by hyphens")
        if not isinstance(feature, dict):
            errors.append(f"{where} must be an object")
            continue
        if not isinstance(feature.get("label"), str) or not feature["label"].strip():
            errors.append(f"{where}.label must say what the feature does")
        if feature.get("effect") not in EFFECTS:
            errors.append(f"{where}.effect must be one of {', '.join(EFFECTS)}")
        named.update(_scopes(f"{where}.scopes", feature.get("scopes", []), errors))
    for scope in scopes:
        if scope not in named:
            errors.append(
                f"settings.signIn.scopes asks for {scope!r}, which no feature names: consent is "
                "asked by feature, so each scope must serve one"
            )
    implies = block.get("implies", {})
    if not isinstance(implies, dict):
        errors.append("settings.signIn.implies must be an object of scope lists by scope")
    else:
        for scope, included in implies.items():
            if not _SCOPE.fullmatch(str(scope)):
                errors.append(
                    f"settings.signIn.implies has {scope!r}, which is not a scope name "
                    "(RFC 6749 §3.3)"
                )
            _scopes(f"settings.signIn.implies.{scope}", included, errors)
    if ACCOUNT_SIGN_IN not in manifest.requiresCoreFeatures:
        errors.append(
            f"an app that declares settings.signIn must list {ACCOUNT_SIGN_IN!r} in "
            "requiresCoreFeatures, so a core that cannot sign it in refuses it rather than running "
            "it signed out"
        )
    return errors
