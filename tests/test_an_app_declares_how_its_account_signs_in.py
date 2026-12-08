"""An app declares how its account signs in to a service, and the declaration is checked (#3862).

An app that connects to mail, a calendar or a code host asked for a pasted token: its manifest had
no way to say "sign in here". Now ``settings.signIn`` names the service's addresses, the scopes it
asks for, and the features they serve, and ``AppManifest.validate`` refuses one it may not
declare. Until this core can sign an app in, an app that declares one requires the
``account-sign-in`` core feature, so it is refused at install rather than run signed out.

The sign-in runs on PersonalClaw's one OAuth client, the one a remote MCP server's sign-in runs on;
the rows at the end hold that client's parts as both callers use them.

Test list first: the closest existing tests are ``tests/test_app_manifest.py``, which holds the
manifest's other fields to ``AppManifest.validate``, and
``tests/test_mcp_remote_servers_sign_in_with_oauth.py``, which signs a remote MCP server in through
the same client. Neither is extended: both are deep, the first for its property runs and the second
for the real MCP and authorization servers it starts, while the declaration's rules and the
client's parts are held here at their seams, in the quick tier.
"""

from __future__ import annotations

import asyncio
import copy

import pytest

from personalclaw import oauth_client
from personalclaw.apps.manifest import AppManifest
from personalclaw.apps.sign_in_declaration import (
    ACCOUNT_SIGN_IN,
    sign_in_declaration,
    sign_in_refusals,
)

pytestmark = [pytest.mark.quick, pytest.mark.security]

SIGN_IN = {
    "authorizeUrl": "https://accounts.example.com/authorize",
    "tokenUrl": "https://accounts.example.com/token",
    "revokeUrl": "https://accounts.example.com/revoke",
    "issuer": "https://accounts.example.com",
    "when": "first_use",
    "scopes": ["mail.read", "mail.send"],
    "features": {
        "read-mail": {"label": "Read your mail", "scopes": ["mail.read"], "effect": "read"},
        "send-mail": {"label": "Send mail as you", "scopes": ["mail.send"], "effect": "send"},
    },
    "implies": {"mail.modify": ["mail.read"]},
}


def _manifest(sign_in: object = None, *, features=("account-settings", ACCOUNT_SIGN_IN)):
    settings: dict = {"type": "object", "properties": {"label": {"type": "string"}}}
    if sign_in is not None:
        settings["signIn"] = sign_in
    return AppManifest.from_dict(
        {
            "name": "mailbox",
            "version": "1.0.0",
            "description": "Your mail",
            "requiresCoreFeatures": list(features),
            "settings": settings,
        }
    )


def _with(**changes) -> dict:
    block = copy.deepcopy(SIGN_IN)
    for key, value in changes.items():
        if value is None:
            block.pop(key, None)
        else:
            block[key] = value
    return block


def test_a_declared_sign_in_is_read_as_written():
    manifest = _manifest(SIGN_IN)
    assert sign_in_refusals(manifest) == []
    declared = sign_in_declaration(manifest)
    assert declared is not None
    assert declared.token_url == "https://accounts.example.com/token"
    assert declared.issuer == "https://accounts.example.com"
    assert [(f.id, f.effect) for f in declared.features] == [
        ("read-mail", "read"),
        ("send-mail", "send"),
    ]
    assert declared.implies == {"mail.modify": ("mail.read",)}


def test_an_app_with_no_sign_in_declares_none():
    manifest = _manifest()
    assert sign_in_refusals(manifest) == [] and sign_in_declaration(manifest) is None


def test_a_service_on_this_machine_may_be_plain_http():
    block = _with(
        authorizeUrl="http://127.0.0.1:9100/authorize", tokenUrl="http://localhost:9100/token"
    )
    assert sign_in_refusals(_manifest(block)) == []


@pytest.mark.parametrize(
    "block, says",
    [
        ("nope", "settings.signIn must be an object"),
        (_with(tokenUrl=None), "settings.signIn.tokenUrl must be an address"),
        (_with(authorizeUrl="http://accounts.example.com/a"), "not an HTTPS address"),
        (_with(revokeUrl="https:///revoke"), "names no host"),
        (_with(clientSecret="x"), "'clientSecret', which a sign-in does not declare"),
        (_with(when="always"), "settings.signIn.when must be one of install, first_use"),
        (_with(scopes=["mail read"]), "not a scope name"),
        (_with(scopes=["mail.read", "mail.read"]), "more than once"),
        (_with(scopes=["mail.read", "calendar"]), "'calendar', which no feature names"),
        (
            _with(
                features={"Read_Mail": {"label": "x", "scopes": ["mail.read"], "effect": "read"}}
            ),
            "lowercase words joined by hyphens",
        ),
        (
            _with(
                features={"read-mail": {"label": " ", "scopes": ["mail.read"], "effect": "read"}}
            ),
            "label must say what the feature does",
        ),
        (
            _with(
                features={"read-mail": {"label": "x", "scopes": ["mail.read"], "effect": "delete"}}
            ),
            "effect must be one of read, change, send",
        ),
        (_with(implies={"mail.modify": "mail.read"}), "implies.mail.modify must be a list"),
        (_with(implies={'bad scope"': ["mail.read"]}), "which is not a scope name"),
        (_with(tokenUrl="https://u:p@accounts.example.com/t"), "carries a user name or password"),
        (_with(revokeUrl="https://user@accounts.example.com/r"), "carries a user name or password"),
    ],
)
def test_a_sign_in_it_may_not_declare_is_refused(block, says):
    """🔴 Before: ``settings.signIn`` was read as nothing at all, whatever it said."""
    refusals = sign_in_refusals(_manifest(block))
    assert any(says in r for r in refusals), refusals
    assert any(says in r for r in _manifest(block).validate()), "validate() names it too"
    assert sign_in_declaration(_manifest(block)) is None


@pytest.mark.parametrize(
    "address",
    [
        "https://[::1",
        "https://[bad]/t",
        "https://accounts.example.com:99999/t",
        "https://u:p＠a.example/t",
    ],
)
def test_an_address_that_is_no_address_is_refused_by_name_never_raised(address):
    """🔴 Before: ``urlsplit``'s ValueError came out of ``validate()``, so an install read a bare
    error instead of the field that was wrong."""
    refusals = _manifest(_with(tokenUrl=address)).validate()
    assert any(
        r.startswith("settings.signIn.tokenUrl (") and "not an address" in r for r in refusals
    ), refusals


def test_an_app_that_declares_a_sign_in_requires_the_core_feature():
    refusals = sign_in_refusals(_manifest(SIGN_IN, features=("account-settings",)))
    assert any(ACCOUNT_SIGN_IN in r and "requiresCoreFeatures" in r for r in refusals), refusals


def test_this_core_refuses_to_install_an_app_that_signs_in_yet():
    """Until the sign-in routes exist, an app that needs them is refused, never run signed out, in
    the words every missing core feature is refused in."""
    from personalclaw.apps.core_features import CORE_FEATURES
    from personalclaw.apps.core_version import CORE_COMPAT_INCOMPATIBLE

    assert ACCOUNT_SIGN_IN not in CORE_FEATURES
    verdict = _manifest(SIGN_IN).core_compatibility()
    assert verdict.state == CORE_COMPAT_INCOMPATIBLE and not verdict.admits
    assert f"does not have the core feature '{ACCOUNT_SIGN_IN}' it relies on" in verdict.reason


# ── the one OAuth client, as both callers use it ─────────────────────────────────────────────────


def test_the_authorization_url_carries_pkce_and_state_and_the_resource_only_when_asked():
    verifier, challenge = oauth_client.pkce()
    assert 43 <= len(verifier) <= 128
    state = oauth_client.new_state()
    url = oauth_client.authorization_url(
        "https://as.example.com/authorize?tenant=t",
        client_id="c",
        redirect_uri="http://127.0.0.1:8080/cb",
        state=state,
        challenge=challenge,
        scope="mail.read",
    )
    assert url.startswith("https://as.example.com/authorize?tenant=t&response_type=code")
    assert f"state={state}" in url and "code_challenge_method=S256" in url
    assert "resource=" not in url
    with_resource = oauth_client.authorization_url(
        "https://as.example.com/a",
        client_id="c",
        redirect_uri="r",
        state="s",
        challenge="x",
        resource="https://mcp.example.com/",
    )
    assert "resource=https%3A%2F%2Fmcp.example.com%2F" in with_resource


def test_an_answer_another_server_sent_is_refused():
    issuer = "https://as.example.com"
    assert oauth_client.answer_problem({"iss": issuer + "/"}, issuer, iss_expected=True) is None
    assert oauth_client.answer_problem({"iss": "https://evil.example"}, issuer, iss_expected=False)
    assert oauth_client.answer_problem({}, issuer, iss_expected=True)
    assert oauth_client.answer_problem({}, issuer, iss_expected=False) is None


def test_a_sign_in_in_progress_is_one_per_key_and_answers_once():
    store: oauth_client.PendingStore[tuple[str, float]] = oauth_client.PendingStore(
        key=lambda p: p[0], started=lambda p: p[1]
    )
    import time

    now = time.time()
    store.remember("s1", ("mailbox:work", now))
    store.remember("s2", ("mailbox:work", now))
    store.remember("s3", ("mailbox:home", now))
    assert store.take("s1") is None, "a newer sign-in to the same account replaces it"
    assert store.take("s2") == ("mailbox:work", now)
    assert store.take("s2") is None, "an answer is used once"
    store.remember("old", ("x", now - oauth_client.PENDING_TTL_SECS - 1))
    assert store.take("old") is None, "one not finished in time is dropped"


def test_two_renewals_at_once_ask_the_authorization_server_once():
    asked: list[dict] = []
    kept: list[oauth_client.Tokens] = []
    stored = [oauth_client.Tokens("old", "refresh", expires_at=0.0)]

    async def request(url, *, method="GET", headers=None, data=None):
        asked.append({"url": url, "data": data})
        await asyncio.sleep(0.01)
        return oauth_client.Answer(200, {}, b'{"access_token":"new","token_type":"Bearer"}')

    def keep(fresh):
        kept.append(fresh)
        stored[0] = fresh

    grant = oauth_client.Grant(
        key=("app", "mailbox:work"),
        issuer="https://as.example.com",
        token_endpoint="https://as.example.com/token",
        resource=None,
        request=request,
        stored=lambda: stored[0],
        client=lambda: oauth_client.Client("c", "", "none", registered=False),
        keep=keep,
        end=lambda reason, step: None,
        client_refused=lambda client: None,
        signed_out=lambda: "signed out",
        ended=lambda reason, step: f"ended: {reason}. {step}",
        forgot_client=lambda issuer, client: ("forgot", "again"),
        sign_in_again="Sign in again.",
        name="mailbox",
        renewed=lambda: None,
    )

    async def both():
        return await asyncio.gather(oauth_client.usable(grant), oauth_client.usable(grant))

    first, second = asyncio.run(both())
    assert first.access_token == second.access_token == "new"
    assert len(asked) == 1 and b"grant_type=refresh_token" in asked[0]["data"]
    assert b"resource=" not in asked[0]["data"], "a grant for no resource sends none"
    assert kept[0].refresh_token == "refresh", "a renewal that gives no refresh token keeps the old"


def test_a_refused_renewal_ends_the_sign_in():
    ended: list[tuple[str, str]] = []

    async def request(url, *, method="GET", headers=None, data=None):
        return oauth_client.Answer(400, {}, b'{"error":"invalid_grant"}')

    grant = oauth_client.Grant(
        key=("app", "mailbox:home"),
        issuer="https://as.example.com",
        token_endpoint="https://as.example.com/token",
        resource=None,
        request=request,
        stored=lambda: oauth_client.Tokens("old", "refresh", expires_at=0.0),
        client=lambda: oauth_client.Client("c", "", "none", registered=False),
        keep=lambda fresh: None,
        end=lambda reason, step: ended.append((reason, step)),
        client_refused=lambda client: None,
        signed_out=lambda: "signed out",
        ended=lambda reason, step: f"ended: {reason}. {step}",
        forgot_client=lambda issuer, client: ("forgot", "again"),
        sign_in_again="Sign in again.",
        name="mailbox",
        renewed=lambda: None,
    )
    with pytest.raises(oauth_client.SignInRequired, match="refused to renew it"):
        asyncio.run(oauth_client.usable(grant))
    assert ended == [("as.example.com refused to renew it (invalid_grant)", "Sign in again.")]
