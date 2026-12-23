"""``personalclaw auth`` — manage the owner login.

The CLI is the ONLY way a password is set. There is no "set the password over the API"
endpoint, and `auth.login_enabled` being PATCH-editable does not change that: a credential
is not a setting. A password that arrives in a request body ends up in whatever logs,
proxies and browser histories sit in front of the gateway, whereas a `getpass` prompt on
the box itself has none of that exhaust.

Nothing here reveals a stored secret. `auth status` reports whether a credential exists,
never the hash; `auth totp setup` prints the new secret exactly once because the user has
to type it into an authenticator app, and says so. `auth enroll` prints a short single-use
code for pairing another device — the store keeps only its hash, so it cannot be read back.
"""

from __future__ import annotations

import contextlib
import getpass
import os
import sys
from typing import Any

from personalclaw.auth import credentials as creds
from personalclaw.cli_output import explain, print_json
from personalclaw.security import terminal_text


def _print_status(args: Any = None) -> int:
    st = creds.status()
    cfg = _auth_config()
    if getattr(args, "as_json", False):
        # `config get auth` holds neither the credential nor the 2FA fact: this does.
        print_json(
            {
                "login_enabled": bool(cfg.get("login_enabled")),
                "credential_set": bool(st["configured"]),
                "username": (st["username"] or None) if st["configured"] else None,
                "totp_enrolled": bool(st["totp_enabled"]),
                "require_totp": bool(cfg.get("require_totp")),
                "session_ttl": cfg.get("session_ttl"),
                "lockout_threshold": cfg.get("lockout_threshold"),
                "lockout_window": cfg.get("lockout_window"),
            }
        )
        return 0
    print("Owner login")
    print(f"  enabled:     {'yes' if cfg.get('login_enabled') else 'no'}")
    if st["configured"]:
        print(f"  credential:  set for {st['username']!r} ({st['algo']}, {st['updated_at']})")
    else:
        print("  credential:  NOT set — run `personalclaw auth set-password`")
    print(f"  2FA (TOTP):  {'on' if st['totp_enabled'] else 'off'}")
    print(f"  session TTL: {cfg.get('session_ttl')}")
    print(f"  lockout:     after {cfg.get('lockout_threshold')} tries, {cfg.get('lockout_window')}")
    if cfg.get("login_enabled") and not st["configured"]:
        # Not a crash, but the one combination that guarantees nobody can log in. Say so
        # plainly rather than letting it be discovered at the login page.
        print()
        print("⚠️  Login is enabled but no credential is set — password login cannot succeed.")
        print("   The local token link still works. Set a password, or run `auth disable`.")
    if cfg.get("require_totp") and not st["totp_enabled"]:
        print()
        print("⚠️  A 2FA code is required but no TOTP secret is enrolled — login would fail.")
        print("   Run `personalclaw auth totp setup`, or turn require_totp off.")
    return 0


def _auth_config() -> dict:
    from personalclaw.config.loader import AppConfig

    return AppConfig.load().to_dict().get("auth", {})


def _set_auth_field(name: str, value: object) -> None:
    """Write one `auth.*` field into config.json, preserving everything else, in the config
    transaction — so a running gateway saving a setting at the same moment keeps it."""
    from personalclaw.config.loader import ConfigWriteError
    from personalclaw.config.transactions import mutate_config

    def _apply(data: dict) -> None:
        section = data.get("auth")
        if not isinstance(section, dict):
            section = data["auth"] = {}
        section[name] = value

    try:
        mutate_config(_apply)
    except ConfigWriteError as exc:
        print(f"❌ {terminal_text(str(exc))}", file=sys.stderr)
        raise SystemExit(1) from exc


def _read_new_password() -> str | None:
    """Prompt twice for a password. Returns None if the user aborted or they differed."""
    if not sys.stdin.isatty():
        # Deliberately refuse to read a password from a pipe. A piped secret is one that
        # came from a shell history, a script, or a CI log — see `auth bootstrap` for the
        # unattended path, which takes it from the environment instead.
        print("❌ A password must be typed at a terminal.", file=sys.stderr)
        print(
            "   For unattended installs set PERSONALCLAW_LOGIN_USER/PERSONALCLAW_LOGIN_PASSWORD",
            file=sys.stderr,
        )
        print("   and the gateway will enroll it on first start.", file=sys.stderr)
        return None
    try:
        first = getpass.getpass("New password: ")
        second = getpass.getpass("Confirm password: ")
    except (KeyboardInterrupt, EOFError):
        print("\nAborted.", file=sys.stderr)
        return None
    if first != second:
        print("❌ The passwords did not match.", file=sys.stderr)
        return None
    return first


def auth_cmd(args) -> int:
    """``personalclaw auth [status|set-password|enable|disable|totp|enroll|revoke|rotate-key]``.

    A bare ``auth`` shows the status. So does anything else the dispatch below does not name,
    the one answer that changes nothing (the parser allows no other command).
    """
    action = str(getattr(args, "auth_command", "") or "")

    if action == "set-password":
        user = str(getattr(args, "user", "") or "").strip() or os.environ.get("USER", "owner")
        plaintext = _read_new_password()
        if plaintext is None:
            return 1
        try:
            creds.set_password(user, plaintext)
        except ValueError as exc:
            print(f"❌ {terminal_text(str(exc))}", file=sys.stderr)
            return 1
        except creds.CredentialError as exc:
            print(f"❌ {terminal_text(str(exc))}", file=sys.stderr)
            return 1
        print(f"✅ Password set for {user!r} ({creds.credentials_path()}, 0600).")
        if not _auth_config().get("login_enabled"):
            print("   Login is still off — run `personalclaw auth enable` to offer the form.")
        return 0

    if action == "enable":
        if not creds.has_credentials():
            print(
                "❌ No credential is set. Run `personalclaw auth set-password` first.",
                file=sys.stderr,
            )
            print(
                "   Enabling login without one would offer a form nobody can pass.", file=sys.stderr
            )
            return 1
        _set_auth_field("login_enabled", True)
        print("✅ Owner login enabled. Restart the gateway for it to take effect.")
        print("   The local token link keeps working — it stays the escape hatch.")
        return 0

    if action == "disable":
        _set_auth_field("login_enabled", False)
        print("✅ Owner login disabled. The stored credential is kept.")
        print("   Use `personalclaw auth set-password` to change it.")
        return 0

    if action == "totp":
        return _totp_cmd(args)

    if action == "enroll":
        return _enroll_cmd(args)

    if action == "revoke":
        return _revoke_cmd(args)

    if action == "rotate-key":
        return _rotate_key_cmd(args)

    return _print_status(args)


def _enroll_cmd(args) -> int:
    """``personalclaw auth enroll [--label NAME] [--explain] | --clear`` — a single-use device code.

    stdout is the code alone (``7K4M-QP93``), so it can be piped; what it is and how it is used is
    ``--explain``'s, on stderr. ``--clear`` makes no code, so a ``--label`` or ``--explain`` beside
    it is a usage error rather than dropped."""
    from personalclaw.auth import enrollment

    if bool(getattr(args, "clear", False)):
        if getattr(args, "label", None) is not None or getattr(args, "explain", False):
            print(
                "❌ auth enroll --clear makes no code, so it takes neither --label nor --explain.",
                file=sys.stderr,
            )
            return 2
        enrollment.clear_codes()
        print("✅ Cleared every outstanding enrollment code.")
        return 0

    code, _expires_at = enrollment.issue_code(label=str(getattr(args, "label", "") or ""))
    mins = enrollment.CODE_TTL_SECS // 60
    print(enrollment.format_code(code))
    explain(
        args,
        f"Enrollment code, single use, valid for {mins} minutes. Open the dashboard on the other "
        "device and enter it. It is shown once, works exactly once, and expires on its own: "
        "losing it costs nothing, just run this again.",
    )
    return 0


def _revoke_cmd(args) -> int:
    """``personalclaw auth revoke --all`` — end every session.

    **Routed through the RUNNING gateway**, not by editing the session file. Clearing the file
    from a separate process leaves the live gateway's in-memory nonce set untouched, so it keeps
    honoring exactly the sessions you just tried to kill — the command prints success and the
    stolen cookie still works. Found in live validation, which is the only place a
    two-process-state bug like this shows up.

    The gateway is this home's (``home_gateway.reach``). Only when no gateway of this home is
    running is the store cleared here: nothing is holding contradictory state then, and refusing
    would leave no way to revoke offline. A port named that is not this home's gateway, or a
    gateway that refused, changes nothing.

    Only `--all` is offered. A per-nonce revoke would mean printing live nonces to choose one,
    and a nonce in a terminal or shell history is a credential.
    """
    if not bool(getattr(args, "all", False)):
        print("Usage: personalclaw auth revoke --all", file=sys.stderr)
        print(
            "  Ends every dashboard session. You will need to log in (or use a token) again.",
            file=sys.stderr,
        )
        return 2

    from personalclaw import home_gateway

    try:
        gateway = home_gateway.reach(getattr(args, "port", None))
    except home_gateway.NoGatewayRunning:
        if not _sessions_here().revoke_all_sessions():
            print(
                "❌ Nothing was revoked: the session store couldn't be saved. Fix: check that the "
                "disk has space and that PersonalClaw's home folder can be written, then run "
                "this again.",
                file=sys.stderr,
            )
            return 1
        print("✅ Revoked every stored session (no gateway was running).")
        print("   Your password and 2FA enrollment are untouched.")
        return 0
    except home_gateway.GatewayError as exc:
        print(f"❌ {terminal_text(str(exc))} Nothing was revoked.", file=sys.stderr)
        return 1
    try:
        status, answer = gateway.post("/api/logout", {}, secret_header="X-Local-Secret")
    except home_gateway.GatewayError as exc:
        print(f"❌ {terminal_text(str(exc))} Nothing was revoked.", file=sys.stderr)
        return 1
    error = answer.get("error")
    if isinstance(error, dict) and error.get("code") == "sign_out_unsaved":
        print(f"❌ {terminal_text(home_gateway.error_text(answer, status))}", file=sys.stderr)
        return 1
    if status != 200 or not answer.get("ok"):
        print(
            "❌ The gateway did not revoke the sessions: "
            f"{terminal_text(str(home_gateway.error_text(answer, status)))}",
            file=sys.stderr,
        )
        return 1
    print("✅ Revoked every dashboard session (live gateway + on disk).")
    print("   Your password and 2FA enrollment are untouched.")
    return 0


def _sessions_here() -> Any:
    """The session module, for acting on the store in THIS process — only when no gateway is
    running, since a running one holds the sessions (and the key) in memory. One import site for
    both commands that fall back to it."""
    import personalclaw.dashboard.token_auth as token_auth

    return token_auth


def _rotate_key_cmd(args) -> int:
    """``personalclaw auth rotate-key`` — replace the key every sign-in is signed with.

    Signs out every browser, paired device and token at once (``token_auth.rotate_signing_key``),
    and each is told why when it next connects. For when the key, or a sign-in, may have been
    copied: signing sessions out one by one leaves the key that could mint new ones.

    **Routed through the RUNNING gateway**, for the reason ``auth revoke --all`` is: it holds the
    key and every live session in memory, so a key written from another process would leave it
    signing and accepting with the old one until it restarted. It goes to this home's gateway
    (``home_gateway.reach``) signed in as the owner with the local secret
    (``HomeGateway.sign_in``). With no gateway of this home running there is nothing holding the
    old key, so it is replaced here; a port named that is not this home's gateway changes nothing.
    """
    from personalclaw import home_gateway

    try:
        gateway = home_gateway.reach(getattr(args, "port", None))
    except home_gateway.NoGatewayRunning:
        gateway = None
    except home_gateway.GatewayError as exc:
        print(f"❌ {terminal_text(str(exc))} Nobody was signed out.", file=sys.stderr)
        return 1
    if gateway is None:
        sessions = _sessions_here()
        try:
            signed_out = sessions.rotate_signing_key(actor="cli")
        except sessions.KeyNotReplaced as exc:
            print(
                f"❌ Every sign-in was signed out ({exc.signed_out} ended), but the new key "
                "couldn't be written, so the old key still signs new sign-ins: "
                f"{terminal_text(str(exc))}",
                file=sys.stderr,
            )
            return 1
        except OSError as exc:
            print(
                "❌ The key could not be replaced, so nobody was signed out: "
                f"{terminal_text(str(exc))}",
                file=sys.stderr,
            )
            return 1
    else:
        token = ""
        try:
            token = str(gateway.sign_in("1m").get("token") or "")
            status, answer = gateway.post(
                "/api/auth/rotate-key",
                {"confirm": True},
                secret_header="X-Local-Secret",
                bearer=token,
            )
        except home_gateway.GatewayError as exc:
            _sign_out_after_no_rotation(gateway, token)
            print(f"❌ {terminal_text(str(exc))} Nobody was signed out.", file=sys.stderr)
            return 1
        if status != 200:
            _sign_out_after_no_rotation(gateway, token)
        error = answer.get("error")
        if isinstance(error, dict) and error.get("code") == "key_not_replaced":
            print(f"❌ {terminal_text(home_gateway.error_text(answer, status))}", file=sys.stderr)
            return 1
        if status != 200 or not answer.get("ok"):
            print(
                "❌ The gateway did not replace the key, so nobody was signed out: "
                f"{terminal_text(str(home_gateway.error_text(answer, status)))}",
                file=sys.stderr,
            )
            return 1
        signed_out = int(answer.get("signed_out") or 0)
    ended = f"{signed_out} sign-in{'' if signed_out == 1 else 's'}"
    print(f"✅ Replaced the sign-in key and signed everyone out ({ended} ended).")
    print("   Every browser, paired device and sign-in token is told why the next time it")
    print("   connects. Integration tokens are separate and keep working, and so do the webhook")
    print("   token and webhook sender tokens. To sign this computer's browser back in, run")
    print("   `personalclaw token` and open the link it prints.")
    return 0


def _sign_out_after_no_rotation(gateway: Any, token: str) -> None:
    """End the minute-long sign-in *token* that rotate-key made, once the gateway did not answer
    the rotation with a 200 (``POST /api/auth/logout`` ends the one session it names). Best
    effort: a gateway that cannot be asked keeps it until it expires."""
    from personalclaw import home_gateway

    if not token:
        return
    with contextlib.suppress(home_gateway.GatewayError):
        gateway.post("/api/auth/logout", {}, secret_header="X-Local-Secret", bearer=token)


def _totp_cmd(args) -> int:
    """``personalclaw auth totp [setup] [--rotate] [--json] [--explain]`` and ``totp disable``.

    stdout is the new secret's ``otpauth://`` link alone, the form QR encoders and password
    managers take; ``--json`` gives the secret and the link. What to do with it is
    ``--explain``'s, on stderr, and never holds the secret. A secret already enrolled is replaced
    only with ``--rotate``: replacing it turns the old authenticator entry's codes off, and with
    ``auth.require_totp`` on, login then needs the new one."""
    sub = str(getattr(args, "totp_action", "") or "setup")
    if sub == "disable" and any(
        getattr(args, flag, False) for flag in ("as_json", "explain", "rotate")
    ):
        print(
            "❌ auth totp disable makes no secret, so it takes none of --json, --explain or "
            "--rotate.",
            file=sys.stderr,
        )
        return 2
    if sub == "disable":
        if _auth_config().get("require_totp"):
            # Deleting the secret while login still asks for a code would make password login
            # impossible — the state `auth status` warns about, reached on purpose.
            print(
                "❌ Login still requires a 2FA code (auth.require_totp). Turn that off first "
                "(Settings → Account), then turn 2FA off.",
                file=sys.stderr,
            )
            return 1
        creds.disable_totp()
        print("✅ 2FA turned off and its secret deleted. Turning it on again enrolls a new one.")
        return 0
    if not creds.has_credentials():
        print("❌ Set a password first — 2FA is a second factor, not the first.", file=sys.stderr)
        return 1

    if creds.status()["totp_enabled"] and not getattr(args, "rotate", False):
        print(
            "❌ 2FA is already enrolled. personalclaw auth totp --rotate replaces its secret, and "
            "codes from the old authenticator entry stop working.",
            file=sys.stderr,
        )
        return 1

    from personalclaw.auth.totp import new_secret, provisioning_uri

    secret = new_secret()
    creds.set_totp_secret(secret)
    user = creds.status()["username"] or "owner"
    uri = provisioning_uri(secret, user)
    if getattr(args, "as_json", False):
        print_json({"secret": secret, "uri": uri})
    else:
        print(uri)
    explain(
        args,
        "2FA is enrolled, and this is the only time it is shown. Add it to your authenticator "
        "app: scan the link as a QR code, or type the secret after secret= in it. Then set "
        "auth.require_totp to true (Settings → Account, or config.json) to require the code at "
        "login. Verify a code works BEFORE requiring it.",
    )
    return 0
