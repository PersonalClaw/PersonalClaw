"""Core handlers — page serving, branding, STT transcribe, config, SEL, auth, session workspace."""

import asyncio
import contextlib
import hmac
import json
import logging
import os
from typing import Any

from aiohttp import web
from aiohttp.client_exceptions import ClientConnectionResetError

import personalclaw.validation as _validation_mod
from personalclaw import approval_answer, shutdown_event
from personalclaw.auth import lifetimes
from personalclaw.config.edit_spec import (
    LOOSEN_TITLE,
    ConfigValueError,
    app_write_refusal,
    coerce_edit_value,
    owner_only_setting,
    unconsented_loosening,
)
from personalclaw.config.editable import _EDITABLE_CONFIG
from personalclaw.config.loader import AppConfig, ConfigWriteError
from personalclaw.config.transactions import mutate_config_async
from personalclaw.dashboard.handlers._shared import (
    RefusedInConfigTransaction,
    config_write_refusal,
)
from personalclaw.dashboard.owner_presence import (
    ACTION_SIGN_IN_SETTING,
    loosens_sign_in,
    require_owner_presence,
)
from personalclaw.dashboard.state import DashboardState
from personalclaw.dashboard.token_auth import (
    DEFAULT_TOKEN_TTL_SECS,
    ISSUER_TOKEN,
    MAX_SESSION_TTL_SECS,
    mint_session,
    parse_duration,
)
from personalclaw.frontend import inject_spa_build_meta, served_spa_dist, spa_build_id
from personalclaw.http_errors import consent_required, json_error
from personalclaw.request_validation import bool_field, json_object_body, require_bool
from personalclaw.safety_flags import confirm_granted
from personalclaw.security import SUSPICIOUS_BASH_PATTERNS
from personalclaw.sel import sel_log_async
from personalclaw.stale_write import refusal_outcome, revision_of, stale_write_refusal

logger = logging.getLogger(__name__)

#: The token door's refusal when the session store can't be read or parsed: a sign-in made then
#: would live in this process only. It names the file's path and the error class, and nothing
#: the file holds; only this machine reaches the door (loopback and the local secret).
ERR_STORE_UNREAD = "session_store_unread"
STORE_UNREAD_FOR_TOKEN = (
    "PersonalClaw couldn't read its session store {path} ({why}), so it signed nothing in and "
    "changed nothing. Fix: check that file's owner and permissions, then run this again."
)
#: A note the incident history couldn't take: no OS text, since a remote browser gets it (the
#: history logs why where the write failed).
INCIDENT_NOTE_UNWRITTEN = (
    "The incident history couldn't be written, so the note wasn't kept. The gateway log says why."
)

# The packaged `static/dist`, or the folder the gateway's environment names (`served_spa_dist`).
_DIST_DIR = served_spa_dist()

# The composer mic-recording transcribe cap: a short voice clip (~25 MB ≈ 30+ min
# of speech), deliberately far below the audio-file-upload category so a runaway
# recording can't fill disk. Large audio FILES transcribe via the Files/Knowledge
# upload path + the ffmpeg-segmented STT flow, not this endpoint.
_STT_MIC_CAP_BYTES = 25 * 1024 * 1024


def _sel():
    """Late-binding _sel() for test monkeypatch compatibility."""
    import personalclaw.dashboard.handlers as _pkg  # noqa: F811 — circular import

    return _pkg.sel()


# ── Page ──

_UNBUNDLED_PAGE = """\
<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>PersonalClaw — Build the dashboard</title>
<style>
*{box-sizing:border-box;margin:0}
body{font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;
  min-height:100vh;display:flex;align-items:center;justify-content:center;
  background:linear-gradient(145deg,#0f172a 0%,#1e293b 50%,#0f172a 100%);
  color:#e2e8f0;padding:32px}
.card{max-width:540px;width:100%;background:rgba(30,41,59,.85);
  border:1px solid rgba(148,163,184,.15);border-radius:20px;
  padding:48px 40px;backdrop-filter:blur(12px);
  box-shadow:0 25px 50px -12px rgba(0,0,0,.5)}
.icon{width:64px;height:64px;margin:0 auto 24px;display:flex;
  align-items:center;justify-content:center;
  background:linear-gradient(135deg,#6366f1,#8b5cf6);
  border-radius:16px;box-shadow:0 8px 24px rgba(99,102,241,.3)}
.icon svg{width:32px;height:32px;fill:none;stroke:#fff;stroke-width:2;
  stroke-linecap:round;stroke-linejoin:round}
h1{font-size:1.5rem;font-weight:700;text-align:center;margin-bottom:8px;
  background:linear-gradient(135deg,#c7d2fe,#e0e7ff);
  -webkit-background-clip:text;-webkit-text-fill-color:transparent}
.sub{text-align:center;color:#94a3b8;font-size:.925rem;margin-bottom:32px}
.steps{display:flex;flex-direction:column;gap:12px}
.step{display:flex;align-items:flex-start;gap:12px;
  background:rgba(15,23,42,.6);border:1px solid rgba(148,163,184,.1);
  border-radius:12px;padding:14px 16px;transition:border-color .2s}
.step:hover{border-color:rgba(99,102,241,.4)}
.num{width:24px;height:24px;border-radius:50%;display:flex;
  align-items:center;justify-content:center;font-size:.75rem;
  font-weight:700;background:rgba(99,102,241,.2);color:#a5b4fc;flex-shrink:0}
.step-body{flex:1;min-width:0}
.step-title{font-weight:600;font-size:.875rem;margin-bottom:2px}
.step-cmd{font-family:'SF Mono',Menlo,monospace;font-size:.8rem;
  color:#a5b4fc;background:rgba(99,102,241,.08);border-radius:6px;
  padding:6px 10px;margin-top:6px;display:inline-block;letter-spacing:-.01em}
.note{text-align:center;color:#64748b;font-size:.8rem;margin-top:28px}
.note a{color:#818cf8;text-decoration:none}
.note a:hover{text-decoration:underline}
.pulse{animation:pulse 2s cubic-bezier(.4,0,.6,1) infinite}
@keyframes pulse{0%,100%{opacity:1}50%{opacity:.6}}
</style></head><body>
<div class="card">
  <div class="icon">
    <svg viewBox="0 0 24 24"><path d="M12 2L2 7l10 5 10-5-10-5z"/>
    <path d="M2 17l10 5 10-5"/><path d="M2 12l10 5 10-5"/></svg>
  </div>
  <h1>PersonalClaw dashboard isn't built yet</h1>
  <p class="sub">The gateway is running <span class="pulse">●</span> &mdash;
  build the web UI to get started.</p>
  <div class="steps">
    <div class="step">
      <div class="num">1</div>
      <div class="step-body">
        <div class="step-title">Install dependencies</div>
        <code class="step-cmd">cd web &amp;&amp; npm install</code>
      </div>
    </div>
    <div class="step">
      <div class="num">2</div>
      <div class="step-body">
        <div class="step-title">Build the dashboard</div>
        <code class="step-cmd">npm run build</code>
      </div>
    </div>
    <div class="step">
      <div class="num">3</div>
      <div class="step-body">
        <div class="step-title">Reload this page</div>
        <code class="step-cmd">⌘R or F5</code>
      </div>
    </div>
  </div>
  <p class="note">Or install from a
    <a href="https://github.com/PersonalClaw/PersonalClaw/releases">release</a>
  that bundles the dashboard pre-built.</p>
</div>
</body></html>"""


async def index(request: web.Request) -> web.Response:
    """Serve the React dashboard HTML."""
    react_index = _DIST_DIR / "index.html"
    if not react_index.is_file():
        return web.Response(
            text=_UNBUNDLED_PAGE,
            content_type="text/html",
            status=503,
        )
    html = react_index.read_text(encoding="utf-8")
    # Safe-surfaces mode is stamped into the document itself, so the SPA knows its
    # layer ceiling BEFORE the first app module loads. A fetch would land after that
    # decision, which would make `--safe-surfaces` advisory rather than a recovery mode.
    from personalclaw.surface_layers import inject_safe_meta

    html = inject_safe_meta(html)
    # The build this document is, so the page can tell when the gateway serves a newer one. Off the
    # loop: a new build is a whole file read and hashed.
    html = inject_spa_build_meta(html, await asyncio.to_thread(served_build))
    # The look a browser with none saved opens on, for the inline theme script in <head>: Auto on a
    # new install, Dark on one that ran before (`appearance_start`). Settled at start, read once.
    from personalclaw import appearance_start

    html = appearance_start.inject_meta(html, appearance_start.current())
    # A `?token=` link: the token middleware sets the session cookie on THIS response, so by
    # the time the document runs the URL copy of the credential is only something to leak.
    # The scrub is inlined first in <head> — ahead of every resource declaration, and
    # independent of whether the app bundle then loads at all. It carries the pair of the sign-in
    # the link just made (`link_exchange`), which only this answer ever does.
    if request.query.get("token"):
        from personalclaw.dashboard.owner_token_url import inject_scrub

        html = inject_scrub(html, pair=str(request.get("sign_in_pair") or ""))
    return web.Response(text=html, content_type="text/html")


def served_build() -> str:
    """The interface build the gateway serves (`frontend.spa_build_id`), or "" with none built.
    The document carries it (`index`), and so does a socket's first frames (`ws.api_ws`)."""
    return spa_build_id(_DIST_DIR)


async def favicon(request: web.Request) -> web.StreamResponse:
    """Serve /claw.svg — the favicon index.html declares. Dist-root files have no
    static route (only /assets, /fonts, …), so without this the request fell
    through to the SPA fallback and the "icon" came back as index.html HTML."""
    path = _DIST_DIR / "claw.svg"
    if path.is_file():
        return web.FileResponse(path)
    raise web.HTTPNotFound()


def _dist_root_file(name: str, content_type: str) -> web.StreamResponse:
    """Serve a dist-ROOT file with an explicit content type.

    Two things here are load-bearing for the PWA:

    * **The content type is stated, never guessed.** ``.webmanifest`` is absent from
      Python's ``mimetypes`` table on a stock install, so ``FileResponse`` would send
      ``application/octet-stream`` and the browser would discard the manifest.
    * **A missing file returns a 404 *response*, it does not raise.** ``spa_fallback``
      converts a raised ``HTTPNotFound`` into ``index.html``, and HTML served for
      ``/sw.js`` fails registration on a MIME check while HTML served for the manifest
      fails to parse — both silently, with the app still looking fine. Returning the
      status directly bypasses that middleware entirely.
    """
    path = _DIST_DIR / name
    if path.is_file():
        return web.FileResponse(path, headers={"Content-Type": content_type})
    return web.Response(status=404, text=f"{name} not built", content_type="text/plain")


async def manifest_webmanifest(request: web.Request) -> web.StreamResponse:
    """Serve /manifest.webmanifest — the PWA manifest index.html declares.

    Stays behind session auth (it is not in ``token_auth._BYPASS_*``), which is why
    index.html declares the link with ``crossorigin="use-credentials"``.
    """
    return _dist_root_file("manifest.webmanifest", "application/manifest+json")


async def service_worker(request: web.Request) -> web.StreamResponse:
    """Serve /sw.js — the service worker, from the dist ROOT.

    The path is the scope: a worker served from ``/assets/`` could only control
    ``/assets/``, so this one must stay at the origin root to control the SPA.
    """
    return _dist_root_file("sw.js", "text/javascript")


# The licence notices are third-party text (licences, copyright lines), so they are served as
# plain text with the charset stated, never as a type a browser might render: with the
# ``nosniff`` every response carries (``server.SECURITY_HEADERS``), the browser shows them as
# text and nothing else.
_NOTICE_CONTENT_TYPE = "text/plain; charset=utf-8"


async def third_party_notices(request: web.Request) -> web.StreamResponse:
    """Serve /THIRD_PARTY_NOTICES.txt — the notices of the fonts the dashboard ships.

    Tracked in ``web/public``, so the build copies it to the dist root. Settings → Updates
    links it beside :func:`third_party_notices_npm`.
    """
    return _dist_root_file("THIRD_PARTY_NOTICES.txt", _NOTICE_CONTENT_TYPE)


async def third_party_notices_npm(request: web.Request) -> web.StreamResponse:
    """Serve /THIRD_PARTY_NOTICES_NPM.txt — the licences of the npm packages the dashboard's code
    bundles, which the web build writes from its own module graph because the minifier strips
    every licence comment from the code (``web/scripts/thirdPartyNotices.mjs``)."""
    return _dist_root_file("THIRD_PARTY_NOTICES_NPM.txt", _NOTICE_CONTENT_TYPE)


# Web-font content types, stated explicitly (issue #2916). aiohttp's ``FileResponse``
# resolves the type from its OWN private ``mimetypes`` table
# (``web_fileresponse.CONTENT_TYPES``), which lacks the woff/woff2 entries and does not
# consult ``mimetypes.add_type`` — so a plain static route emits
# ``application/octet-stream``. Same "state the type, never guess" contract that
# ``_dist_root_file`` applies to the PWA root files.
_FONT_CONTENT_TYPES: dict[str, str] = {
    ".woff2": "font/woff2",
    ".woff": "font/woff",
    ".ttf": "font/ttf",
    ".otf": "font/otf",
}


async def font_asset(request: web.Request) -> web.StreamResponse:
    """Serve /fonts/<name> with an explicitly stated Content-Type.

    ``fonts.css`` references these at the absolute path ``/fonts/*.woff2``. Served
    through ``add_static``, aiohttp's ``FileResponse`` defaults ``.woff2`` to
    ``application/octet-stream`` (see ``_FONT_CONTENT_TYPES`` above) — an incorrect
    Content-Type for a first-party asset that diverges from the project's own tested
    convention and bites under a stricter proxy/CDN or a ``nosniff``-tightening.

    A missing (or non-font) file RETURNS 404, it does not raise: ``spa_fallback`` turns
    a raised ``HTTPNotFound`` for a non-``/fonts/``-excluded GET into ``index.html``, and
    HTML decoded as a font is the "invalid sfntVersion" failure this route exists to
    prevent. Returning the status directly bypasses that middleware.
    """
    name = request.match_info["name"]
    fonts_dir = (_DIST_DIR / "fonts").resolve()
    path = (fonts_dir / name).resolve()
    # Containment guard: ``{name}`` is a single URL-decoded segment, so reject anything
    # that resolves outside the fonts directory before touching the filesystem.
    if fonts_dir not in path.parents or not path.is_file():
        return web.Response(status=404, text="font not found", content_type="text/plain")
    content_type = _FONT_CONTENT_TYPES.get(path.suffix.lower())
    if content_type is None:
        return web.Response(status=404, text="unsupported font type", content_type="text/plain")
    return web.FileResponse(path, headers={"Content-Type": content_type})


# ── STT (Speech-to-Text) ──

#: How long the microphone's route waits for the bound speech model to say whether it is ready.
_STT_READY_WITHIN_S = 45.0
_STT_NOT_READY_IN_TIME = (
    "The speech model didn't say whether it's ready within 45 seconds. Pick another speech model "
    "in Settings → Models & Providers → Models, or see Settings → Health → Doctor."
)


async def _stt_refusal() -> web.Response | None:
    """Why the microphone can't transcribe now, as its answer, or ``None`` when it can: the
    bound model's own reason (``stt_unavailable``), or that it didn't say in time."""
    from personalclaw.transcribe import is_available, unavailable_sentence

    try:
        ready = await asyncio.wait_for(is_available(), timeout=_STT_READY_WITHIN_S)
    except asyncio.TimeoutError:
        return json_error("stt_timeout", message=_STT_NOT_READY_IN_TIME, status=504)
    if ready:
        return None
    # Why, in a sentence the composer shows as it is (the provider's own reason, or what is
    # missing), and the code it keys on: it matched "not available" in the words, and sent
    # the user to set up a model already bound.
    return web.json_response(
        {"error": await unavailable_sentence(), "code": "stt_unavailable"}, status=503
    )


async def _spool_clip(field: Any) -> tuple[str, int] | web.Response:
    """The uploaded clip in a temp file, ``(path, size)``, or the 413 once it passes the cap.

    This is the composer's mic-recording transcribe path — a short voice clip, NOT a
    large-audio-file upload (those go through Files/Knowledge and get the ffmpeg-segmented STT
    path). It is capped well below the audio-upload category via the shared policy's
    per-surface override so a runaway mic blob can't fill disk."""
    import tempfile

    from personalclaw.uploads.policy import check_upload
    from personalclaw.uploads.spool import Spool

    # Use uploaded filename extension (recording.webm / .mp4 / .ogg)
    fname = getattr(field, "filename", None) or "recording.webm"
    ext = os.path.splitext(fname)[1] or ".webm"
    field_mime = (getattr(field, "headers", {}) or {}).get("Content-Type") or None
    fd, tmp = tempfile.mkstemp(suffix=ext)
    kept = False
    try:
        os.close(fd)
        size = 0
        with open(tmp, "wb") as f:
            spool = Spool(f)
            while chunk := await field.read_chunk(8192):
                size += len(chunk)
                if size > _STT_MIC_CAP_BYTES:
                    reason = check_upload(
                        fname, field_mime, size=size, override_limit=_STT_MIC_CAP_BYTES
                    ).reason
                    return web.json_response({"error": reason}, status=413)
                await spool.write(chunk)
            await spool.flush()
        kept = True
        return tmp, size
    finally:
        if not kept:
            with contextlib.suppress(OSError):
                os.unlink(tmp)


def _clip_seconds(request: web.Request) -> float | None:
    """The clip's length the composer sends (``?seconds=``), or ``None`` when it sends none."""
    try:
        seconds = float(request.query.get("seconds", ""))
    except ValueError:
        return None
    return seconds if 0 < seconds < 24 * 3600 else None


async def _stt_bias_terms() -> list[str] | None:
    """The Lexicon's terms to bias the decoder toward, or ``None``.

    Lexicon wiring: the mic is a transcription surface like any other, so it gets the same two
    Lexicon halves knowledge ingestion has — bias the decoder toward the user's terms before
    decoding (here), and run the learned-corrections pass after (:func:`_stt_corrected`). Both
    halves are best-effort: a Lexicon failure must never break dictation."""
    try:
        from personalclaw.lexicon import select_bias_terms  # noqa: F811

        return (await select_bias_terms()) or None
    except Exception:
        logger.debug("lexicon bias-term selection failed (non-fatal)", exc_info=True)
        return None


def _stt_corrected(result: Any) -> str:
    """The transcript's text after the Lexicon's learned corrections, then redaction.

    The redaction MUST stay downstream of correction: correct() re-derives the flat text from
    raw segment words, which would undo any redaction applied further up the transcribe layer."""
    if result.segments:
        try:
            from personalclaw.lexicon import current_lexicon  # noqa: F811

            svc = current_lexicon()
            if svc.store.count_terms() > 0:
                svc.correct(result)
        except Exception:
            logger.debug("lexicon correction failed (non-fatal)", exc_info=True)
    text = result.text
    if text:
        from personalclaw.security import (  # noqa: F811
            redact_credentials,
            redact_exfiltration_urls,
        )

        text, _ = redact_exfiltration_urls(text)
        text, _ = redact_credentials(text)
    return text or ""


async def api_stt_transcribe(request: web.Request) -> web.Response:
    """POST /api/stt/transcribe — transcribe uploaded audio via the active STT model.

    The wait is held to a deadline that scales with the clip (``?seconds=<length>``, which the
    composer sends; else the clip's own header or its size): past it the answer is
    ``stt_timeout`` with a sentence, while the run goes on, so a retry of the same clip picks it
    up (``stt.runs``). An in-process model runs off the gateway's event loop, and one stuck on
    earlier clips answers ``stt_busy`` at once.

    Two duplex-loop behaviors ride on this endpoint. Both keyed
    off the query string, because the body is a streamed multipart upload whose
    first part must stay the audio:

    * ``?duplex=true&session=<key>`` — a hands-free capture. The transcript is
      checked against the last text spoken for that session; speaker bleed comes
      back as ``{"text": "", "filtered": "echo"}`` so the dashboard can say why
      nothing happened instead of looking deaf.
    * The response carries ``input_origin: "voice"`` and, when the disclaimer is
      enabled, the line the frontend submits with the turn.
    """
    from personalclaw.stt import runs
    from personalclaw.stt.provider import SttError
    from personalclaw.voice.duplex import VOICE_DISCLAIMER, is_echo

    refused = await _stt_refusal()
    if refused is not None:
        return refused

    ctype = request.headers.get("Content-Type", "")
    if not ctype.lower().startswith("multipart/"):
        return web.json_response(
            {"error": "multipart/form-data with an 'audio' field is required"},
            status=400,
        )
    try:
        reader = await request.multipart()
    except (ValueError, AssertionError, RuntimeError) as exc:
        # The class only: the parser's own text is the log's (an answer carries no raw error).
        logger.debug("could not parse a multipart body", exc_info=True)
        return web.json_response(
            {"error": f"failed to parse multipart body ({type(exc).__name__})"},
            status=400,
        )
    field = await reader.next()
    if field is None or not hasattr(field, "name") or field.name != "audio":  # type: ignore[union-attr]  # noqa: E501
        return web.json_response({"error": "missing audio field"}, status=400)

    # The Lexicon's terms are read before the clip is spooled: nothing is awaited between the spool
    # and the run taking the file, so a cancel (the gateway stopping) never leaves a recording.
    bias_terms = await _stt_bias_terms()
    clip = await _spool_clip(field)
    if isinstance(clip, web.Response):
        return clip
    tmp, size = clip
    try:
        # A transcript (empty when there was no speech), or SttError saying why there is none
        # — answered below as a 502 with that sentence, never as an empty recording. The run owns
        # the clip's file from here.
        result = await runs.transcribe_clip(
            tmp, seconds=_clip_seconds(request), size=size, bias_terms=bias_terms
        )
        text = _stt_corrected(result)

        cfg = AppConfig.load().voice
        duplex = str(request.query.get("duplex", "")).strip().lower() in ("1", "true", "yes")
        if duplex and text and cfg.echo_filter_enabled:
            spoken = request.app["state"].last_spoken(request.query.get("session", ""))
            if spoken and is_echo(text, spoken):
                return web.json_response({"text": "", "filtered": "echo"})

        payload: dict[str, object] = {"text": text, "input_origin": "voice"}
        if text and cfg.voice_disclaimer_enabled:
            payload["disclaimer"] = VOICE_DISCLAIMER
        return web.json_response(payload)
    except runs.TooSlow as exc:
        return json_error("stt_timeout", message=str(exc), status=504)
    except runs.Busy as exc:
        return json_error("stt_busy", message=str(exc), status=503)
    except SttError as exc:
        # The provider said why it could not transcribe; an empty transcript would read as a
        # recording with no speech in it.
        logger.warning("STT transcribe failed: %s", exc)
        return web.json_response({"error": str(exc)}, status=502)
    except Exception:
        logger.exception("STT transcribe failed")
        return web.json_response({"error": "transcription failed"}, status=500)


# ── Security Event Log API ──


async def api_sel_rotate(request: web.Request) -> web.Response:
    """POST /api/sel/rotate — archive existing SEL log and start a fresh chain.

    Recovers from a broken HMAC chain. The previous log file moves into ``sel_archive/``
    under a UTC timestamp (where retention and snapshots cover it) unless
    ``{"archive": false}`` is sent. An archive that could not be written leaves the log where
    it was and answers ``sel_archive_failed``: a 200 there rendered as "a fresh chain has
    started" when nothing had changed.
    """
    body = await json_object_body(request)
    archive = bool_field(body, "archive", default=True)
    result = _sel().rotate(archive=archive)
    if not result.get("rotated"):
        return json_error("sel_archive_failed", status=500)
    archived = str(result.get("archive_path") or "")
    if archived:
        # Its place in the home (`sel_archive/<file>`), not its absolute path: a browser gets this.
        from pathlib import Path

        where = Path(archived)
        result = {**result, "archive_path": f"{where.parent.name}/{where.name}"}
    return web.json_response(result)


async def api_security_stats(_request: web.Request) -> web.Response:
    """GET /api/security/stats — live security feature counts.

    ``child_ceilings`` says whether Max memory and Max processes contain an agent child on this
    host (``sandbox.child_ceilings_note``). On macOS they do not, and until this the one place
    that said so was a warning in the gateway log.
    """
    from personalclaw.sandbox import child_ceilings_note
    from personalclaw.shell_denylist import denied_command_patterns

    denied = len(denied_command_patterns())

    # Tools, not constants: the panel's hint says "Tools with enforced argument
    # validation", so the number must come from the enforcement maps themselves
    # (issue 592 — the old dir() sweep over *_SCHEMA names both undercounted the
    # gated set and read as a coverage figure it wasn't).
    schemas = len(_validation_mod.validated_tool_names())

    ceilings_note = child_ceilings_note()

    # 5 output paths where redaction is applied (architectural constant from
    # security-deep-dive.md): dashboard streaming mid-flush, dashboard streaming
    # trailing, dashboard non-chunk messages, dashboard history save, channel final.
    return web.json_response(
        {
            "denied_commands": denied,
            "suspicious_patterns": len(SUSPICIOUS_BASH_PATTERNS),
            "tool_schemas": schemas,
            "redaction_paths": 5,
            "child_ceilings": {"contained": not ceilings_note, "note": ceilings_note},
        }
    )


async def api_security_denied_commands(_request: web.Request) -> web.Response:
    """GET /api/security/denied-commands — the bash denylist for the Security panel.

    ``builtin`` is the packaged baseline: always-on, read-only, and served with the
    ``baseline`` block the panel needs to say *which* baseline is in force — its
    ``version``, the ``sha256`` captured at import, how many patterns that covers, and
    whether the packaged file on disk still matches (``verified``). A file that has
    diverged is reported, not adopted, so ``count`` stays the number actually enforced.

    ``user_additions`` is the number of user patterns that genuinely *widen* the
    effective set, derived as ``len(effective) - len(baseline)`` rather than by
    counting the config list, because a user entry equal to a built-in is deduped away
    by :func:`denied_command_patterns` and adds nothing. ``user`` is still the raw
    editable list, persisted at ``security.denied_commands`` (edit via PATCH
    /api/config/personalclaw); the baseline has no write path at all.

    Reading this re-verifies the baseline, so viewing the panel while the packaged file
    is diverged writes the same SEL ``baseline_denylist_tamper_attempt`` the periodic
    doctor probe writes. That is deliberate: an owner looking at a diverged baseline is
    an auditable event.
    """
    from personalclaw.shell_denylist import (
        baseline_denied_command_patterns,
        denied_command_patterns,
        verify_baseline_denylist,
    )

    user = list(AppConfig.load().security.denied_commands)
    report = verify_baseline_denylist()
    baseline = list(baseline_denied_command_patterns())
    effective = denied_command_patterns()
    return web.json_response(
        {
            "builtin": baseline,
            "user": user,
            "baseline": {
                "version": report["version"],
                "sha256": report["sha256"],
                "count": report["count"],
                "verified": report["file_verified"],
                "detail": report["detail"],
            },
            "user_additions": len(effective) - len(baseline),
        }
    )


async def api_security_egress(_request: web.Request) -> web.Response:
    """GET /api/security/egress — the operator's outbound-egress overrides for the
    Security panel. Defaults (public-only, no allow/deny) are enforced in code; these
    are the self-hoster's relaxations, edited via PATCH /api/config/personalclaw
    ``security.egress``.

    The object is one document — the panel saves all three keys together — so it carries the
    ``revision`` that write must name (`personalclaw/stale_write.py`), taken from the same value
    the PATCH compares against."""
    eg = _value_in_effect("security.egress")
    return web.json_response({**(eg if isinstance(eg, dict) else {}), "revision": revision_of(eg)})


async def api_security_outside_home(_request: web.Request) -> web.Response:
    """GET /api/security/outside-home — the places outside the home it may be allowed to read.

    Each place says whether it is allowed. Written through PATCH /api/config/personalclaw
    ``security.outside_home``, which asks the owner to confirm an addition.

    ``allowed`` is the whole saved list, which can name a place no longer offered (the sign-in
    of an app since removed), so a write that changes one place keeps the others as they are."""
    from personalclaw import outside_home

    allowed = outside_home.allowed_ids()
    return web.json_response(
        {
            "places": [p.to_dict(allowed=p.id in allowed) for p in outside_home.places()],
            "allowed": sorted(allowed),
        }
    )


# ── PersonalClaw Config API ──
#: The three `agent.*` fields `PUT /api/config/personalclaw` owns. Their bounds are NOT restated
#: here: all three are declared in `_EDITABLE_CONFIG`, so this used to be a second copy of the
#: same numbers — identical, one edit away from disagreeing. None is a security control, and
#: `tests/test_security_posture_rail.py` keeps it that way: this path carries neither the app
#: refusal nor the consent check, which live on the PATCH, the one writer of those fields.
_AGENT_PUT_FIELDS = ("subagent_max_turns", "max_subagents", "orchestrator_skill")


def _app_config_fields(app_name: str) -> list[str]:
    """The settings the app *app_name* declared in ``permissions.config`` — ``[]`` when none, or
    when its manifest cannot be read (the middleware already refused that case)."""
    from personalclaw.apps.permissions import checker_for

    checker = checker_for(app_name)
    return list(checker.permissions.config) if checker is not None else []


def _app_config_refusal(app_name: str, field: str, operation: str) -> web.Response:
    """``403 config_field_not_declared`` + an SEL row naming the app and the setting.

    ``permissions.api: ["/api/config"]`` reaches the route and says nothing about WHICH setting
    — the same prefix-says-nothing-about-power problem #3602 met for writes, here for reads as
    well: the config holds the owner's whole posture, where their notifications are delivered
    and where their memory vault lives. ``permissions.config`` is the list install consent
    showed, so it is the list an app reaches.
    """
    _sel().log_api_access(
        caller=f"app:{app_name}",
        operation=operation,
        outcome="denied",
        source="app_permissions",
        resources=field,
        error="setting not declared in permissions.config",
    )
    return json_error(
        "config_field_not_declared",
        message=(
            f"{field} is not in this app's permissions.config — declare it in the manifest, "
            "where install consent shows it"
        ),
        status=403,
    )


def _declared_settings(full: dict, fields: list[str]) -> dict:
    """*full* (``AppConfig.to_dict()``) pruned to the dotted *fields*, keeping its nesting, so an
    app reads ``voice.echo_filter_enabled`` at the same place the owner's full read has it."""
    picked: dict = {}
    for dotted in fields:
        node: object = full
        parts = dotted.split(".")
        for part in parts:
            if not isinstance(node, dict) or part not in node:
                break
            node = node[part]
        else:
            cursor = picked
            for part in parts[:-1]:
                cursor = cursor.setdefault(part, {})
            cursor[parts[-1]] = node
    return picked


async def api_personalclaw_config(request: web.Request) -> web.Response:
    """GET/PUT /api/config/personalclaw — read or update PersonalClaw config."""
    if request.method == "PUT":
        caller = request.get("user", "dashboard")

        def _deny(error: str, status: int = 400) -> web.Response:
            _sel().log_api_access(
                caller=caller,
                operation="config.update",
                outcome="denied",
                error=error,
            )
            return web.json_response({"error": error}, status=status)

        try:
            body = await request.json()
        except Exception:
            return _deny("invalid JSON")
        if not isinstance(body, dict):
            return _deny("JSON body must be an object")
        agent_settings = body.get("agent")
        if not isinstance(agent_settings, dict):
            return _deny("agent must be an object")
        agent_fields = _AGENT_PUT_FIELDS
        # An unrecognised key used to be dropped in silence whenever at least one recognised
        # key rode along, so `{"max_subagents": 4, "subagent_max_tunrs": 999}` returned 200
        # and applied half of what was asked.
        unknown = sorted(k for k in agent_settings if k not in agent_fields)
        if unknown:
            return _deny(
                f"unknown agent settings: {', '.join(unknown)} "
                f"(writable: {', '.join(agent_fields)})"
            )
        # An app writes only the settings its manifest declares — none of these three is a
        # security setting (the posture rail's "the put endpoint writes no security setting"
        # row), so the declaration is the whole rule here.
        app_name = request.get("app", "")
        if app_name:
            declared = set(_app_config_fields(app_name))
            for key in agent_settings:
                if f"agent.{key}" not in declared:
                    return _app_config_refusal(app_name, f"agent.{key}", "config.update")
        # Coerce BEFORE taking the lock, into a staging dict. Validation depends only on the
        # request body and `_EDITABLE_CONFIG`, so holding the lock across it would serialise
        # every rejected request behind whoever is writing, for no benefit — and a test asserts
        # a refused PUT answers 400 while the lock is held.
        staged: dict[str, object] = {}
        for key in agent_fields:
            if key not in agent_settings:
                continue
            try:
                staged[key] = coerce_edit_value(
                    f"agent.{key}", agent_settings[key], _EDITABLE_CONFIG[f"agent.{key}"]
                )
            except ConfigValueError as exc:
                # The message names the field: this endpoint can carry several at once, so
                # a bare "must be between 0 and 16" would not say which one was refused.
                return _deny(f"{key} {exc}", exc.status)
        if not staged:
            return _deny("no recognized settings provided")
        applied = list(staged)

        # 🔴 The SAME transaction every config writer takes (`config.transactions`). Both this
        # and PATCH read the current config, change a field and write the file, and
        # `atomic_write` only guarantees the file is never half-written — not that a concurrent
        # writer's change survives. Interleaved, the later writer's read predates the earlier
        # writer's write, so one field silently reverts (#754). The lock spans the READ as well
        # as the write, and it is an OS lock, so a CLI in another terminal waits for it too.
        def _apply(data: dict) -> dict:
            if not isinstance(data.get("agent"), dict):
                data["agent"] = {}
            data["agent"].update(staged)
            return data["agent"]

        try:
            agent = await mutate_config_async(_apply)
        except ConfigWriteError as exc:
            await sel_log_async(
                _sel().log_api_access,
                caller=caller,
                operation="config.update",
                outcome="error",
                error=type(exc).__name__,
            )
            return config_write_refusal(exc)
        # Regenerate or clean up orchestrator skill on toggle, in the same step as the write and
        # before the row: the row is written in a worker thread, and a toggle back landing while
        # it is written must not find this one's skill change still to come.
        if "orchestrator_skill" in applied:
            if agent.get("orchestrator_skill"):
                from personalclaw.dashboard.handlers.agents import _regen_orchestrator  # noqa: F811

                _regen_orchestrator()
            else:
                # Clean up both the current orchestrator/ and the pre-rename
                # conductor/ always-loaded skill dirs.
                try:
                    from personalclaw.skills import SkillsLoader  # noqa: F811

                    for legacy in ("orchestrator", "conductor"):
                        p = SkillsLoader()._dir / legacy / "SKILL.md"
                        if p.exists():
                            p.unlink()
                except Exception:
                    logger.exception("Failed to clean up orchestrator skill")
        await sel_log_async(
            _sel().log_api_access,
            caller=caller,
            operation="config.update",
            outcome="ok",
            resources=",".join(applied),
        )
        return web.json_response({"ok": True})

    full = AppConfig.load().to_dict()
    # 🔴 The full config is the OWNER's read. An app declaring `/api/config` reached this route
    # and was handed every setting — the whole posture, the ntfy topic URL that delivers the
    # owner's notifications, the vault paths — while the reference docs said "owner-only". An
    # app now reads the fields its manifest declares in `permissions.config`, nested as the
    # owner's read nests them, and one that declared none is refused.
    app_name = request.get("app", "")
    if app_name:
        fields = _app_config_fields(app_name)
        if not fields:
            return _app_config_refusal(app_name, "permissions.config", "config.read")
        full = _declared_settings(full, fields)
    return web.json_response(_with_revisions(full))


#: The spec types whose value is a whole DOCUMENT: a list or an object that a ``value`` write
#: replaces wholesale. A page builds that value from the copy it read, so a ``value`` write of one
#: must name the revision it was built from, and a stale copy is refused instead of undoing a change
#: made since (`personalclaw/stale_write.py`). A ``str_list`` also takes the per-item ``add`` and
#: ``remove`` forms, which apply one name to what is stored now and so need no revision.
_DOCUMENT_TYPES = frozenset({"str_list", "egress", "projection_rules", "skill_catalogs"})

#: The editable paths holding a document — the ones a read reports a revision for.
_DOCUMENT_PATHS = tuple(p for p, s in _EDITABLE_CONFIG.items() if s["type"] in _DOCUMENT_TYPES)


def _lookup(full: dict, path_key: str) -> tuple[bool, object]:
    """``(True, value)`` at dotted *path_key* in *full*, or ``(False, None)`` when it is absent."""
    node: object = full
    for part in path_key.split("."):
        if not isinstance(node, dict) or part not in node:
            return False, None
        node = node[part]
    return True, node


def _with_revisions(full: dict) -> dict:
    """*full* as a read hands it out: the settings plus ``revisions``, the revision of each
    document it holds, keyed by dotted path.

    Taken from the very dict being returned, so a revision always describes the value beside it
    and never a later one. A path missing from *full* (an app's pruned read) gets none, and a read
    holding no document at all carries no ``revisions`` key.
    """
    revisions: dict[str, str] = {}
    for path_key in _DOCUMENT_PATHS:
        found, value = _lookup(full, path_key)
        if found:
            revisions[path_key] = revision_of(value)
    return {**full, "revisions": revisions} if revisions else full


def _value_in_effect(path_key: str) -> object:
    """What *path_key* holds right now as the runtime reads it — defaults included.

    Read through `AppConfig.load()` rather than off the raw file, because "does this write
    loosen the control?" is a question about the value in effect: an absent key IS its default,
    and a hand-edited value `load()` normalises is the normalised one. ``None`` when the path
    does not resolve, which every `loosens` rule reads as "cannot prove this is not looser".

    It is also the document a read's revision is taken from (`_with_revisions` walks the same
    ``to_dict()``), which is what lets a write's base be compared against it.
    """
    return _lookup(AppConfig.load().to_dict(), path_key)[1]


def _end_yolo_first(state: DashboardState | None, path_key: str, value: object) -> None:
    """Her off of ``agent.yolo`` ends the live state before the config is written
    (``yolo_switch``): a config that cannot be written must never keep the bypass on, so a refused
    or failed write leaves YOLO off now."""
    if path_key == "agent.yolo" and not value and state is not None:
        state.disable_yolo()


async def _apply_yolo_live(state: DashboardState | None, value: object) -> None:
    """``agent.yolo`` applied to the running instance as the PATCH just saved it, under the
    posture lock the PATCH holds.

    YOLO is an authorization control with a live runtime mechanism (trust_mode),
    and this config field's only other reader is the startup seed — so this PATCH
    used to change the file while the running instance kept its previous posture.
    The OFF direction is the security-relevant one: a user revoking the bypass got
    a UI reading false while approvals stayed bypassed until restart (#672).
    """
    if state is None:
        logger.warning("agent.yolo patched with no dashboard state; live apply skipped")
    elif value:
        # Mirror the startup path exactly: the grant is SEL-audit-GATED (an
        # unauditable permission change is refused, config stays saved for the
        # restart path) and permanent (from_config — the same semantics this
        # same key produces at boot, deliberately unlike the chat pill's TTL).
        try:
            from personalclaw.sel import sel

            await sel_log_async(
                sel().log_api_access,
                caller="dashboard:config",
                operation="mode_change:yolo",
                outcome="enabled",
                resources="config:agent.yolo",
            )
        except Exception:
            logger.error(
                "SEL audit failed; config saved but YOLO NOT enabled live "
                "(matches the startup path's refusal)",
                exc_info=True,
            )
        else:
            state.enable_yolo(from_config=True)
    else:
        # Revocation is deliberately NOT audit-gated: a broken audit sink must
        # never keep the bypass alive. disable_yolo() runs the trust_mode
        # on-disable callback, clearing untrusted per-session auto-approve
        # policies exactly like a TTL expiry would.
        state.disable_yolo()
        try:
            from personalclaw.sel import sel

            await sel_log_async(
                sel().log_api_access,
                caller="dashboard:config",
                operation="mode_change:yolo",
                outcome="disabled",
                resources="config:agent.yolo",
            )
        except Exception:
            logger.warning("SEL audit failed for YOLO disable via config patch", exc_info=True)


def _mark_explain_asked(path_key: str, app_name: str) -> None:
    """After a write of *path_key*: the owner's Explanations default answers the question a new
    chat's window asks once, so the window never asks it. An app's write answers nothing for the
    owner. A store that cannot record it is logged; the setting is written either way.

    On the loop, as the onboarding routes merge, since the merge reads and writes the state with no
    lock of its own."""
    if path_key != "agent.explain" or app_name:
        return
    try:
        from personalclaw import onboarding

        onboarding.merge_onboarding_state({"explain_asked": True})
    except Exception:
        logger.warning("could not record the explanations question as asked", exc_info=True)


async def api_personalclaw_config_patch(request: web.Request) -> web.Response:
    """PATCH /api/config/personalclaw — update a single config field.

    Three body forms:

    * ``{path, value}`` — set the field. When the field holds a document (a list or an object,
      `_DOCUMENT_TYPES`) the value replaces all of it, so the request must name the revision it
      was built from in ``If-Match`` — ``revisions[path]`` from the read. A stale one is refused
      with ``409 stale_write`` and nothing is written.
    * ``{path, add: name}`` / ``{path, remove: name}`` — for a list of names (``str_list``): add
      the name if it is missing, or remove it if present, applied to what is stored at the moment
      of the write. No revision: one name in or out cannot undo anyone else's change.

    Both are decided inside the config transaction (`config.transactions`), so the revision check
    or the add/remove and the write are one step no other writer — this process or another — can
    come between.
    """
    caller = request.get("user")
    if not caller:
        logger.warning(
            "config.patch called without authenticated user; falling back to 'dashboard'"
        )
        caller = "dashboard"

    def _audit(outcome: str, resources: str) -> dict:
        return {
            "caller": caller,
            "operation": "config.patch",
            "outcome": outcome,
            "source": "dashboard",
            "resources": resources,
        }

    def _log_sel(outcome: str, resources: str) -> None:
        _sel().log_api_access(**_audit(outcome, resources))

    def _deny(msg: str, resources: str = "", status: int = 400) -> web.Response:
        _log_sel("denied", resources or msg)
        return web.json_response({"error": msg}, status=status)

    try:
        body = await request.json()
    except Exception:
        return _deny("invalid JSON", "invalid JSON body")
    if not isinstance(body, dict):
        return _deny("JSON body must be an object", "non-dict body")

    # `path` is the field SELECTOR, not a value, so a missing or unusable one is a malformed
    # REQUEST — a different failure from "that field exists but is not editable", and it needs
    # its own arm. Falling through to the allowlist check produced `field not editable: ` with
    # a blank field name, which reads as a truncated string and made a forgotten `path`
    # indistinguishable from a genuine unknown-field rejection (#2926). A non-string `path` was
    # worse than illegible: `dict.get(["a"])` raises on an unhashable key, so the request-shape
    # boundary caught the TypeError and answered a generic `bad_request` that named nothing.
    path_key = body.get("path")
    # Typed once for every form of the body: by the write it is the validated value — `value`
    # itself, or the list an `add`/`remove` makes.
    value: Any = body.get("value")
    if path_key is None:
        return _deny(
            "missing required 'path' (the config field to edit, e.g. agent.yolo)", "missing path"
        )
    if not isinstance(path_key, str):
        return _deny(
            "'path' must be a string naming the config field to edit",
            f"non-string path ({type(path_key).__name__})",
        )
    if not path_key.strip():
        return _deny(
            "'path' is empty — name the config field to edit, e.g. agent.yolo", "empty path"
        )
    spec = _EDITABLE_CONFIG.get(path_key)
    if not spec:
        return _deny(f"field not editable: {path_key}", f"{path_key}={value}")

    # 🔴 AN APP CAN NEVER WRITE A SECURITY SETTING. `permissions.api: ["/api/config"]` is a path
    # prefix: it let an app PATCH `agent.yolo: true` — every tool call auto-approved — or turn the
    # 2FA requirement off, and `confirm: true` did not stop it, because anything holding a session
    # can send the flag. Decided on WHO asks and WHICH field only (`edit_spec.app_write_refusal`),
    # before the value is validated, so a refused app learns nothing about either.
    app_name = request.get("app", "")
    # A setting that is the owner's alone (`edit_spec.OwnerOnlySetting`: the update settings) is
    # refused the same way, in its class's own code and sentence.
    refused = app_write_refusal(path_key, spec, app_name)
    if refused:
        owned = owner_only_setting(spec)
        await sel_log_async(
            _sel().log_api_access,
            caller=f"app:{app_name}",
            operation="config.patch",
            outcome="denied",
            source="app_permissions",
            resources=path_key,
            error=f"{owned.kind} is owner-only" if owned else "security setting is owner-only",
        )
        if owned is not None:
            return json_error("update_setting_owner_only", message=refused, status=403)
        return json_error("security_setting_owner_only", message=refused, status=403)
    # An ordinary setting is still the app's only if its manifest names it — the list install
    # consent showed. Checked after the security refusal so a security setting is refused as
    # what it is, not as merely undeclared (a manifest cannot declare one: validate refuses it).
    if app_name and path_key not in _app_config_fields(app_name):
        return _app_config_refusal(app_name, path_key, "config.patch")

    # Which form: the whole value, or one name added to / removed from a list of names.
    op = "add" if "add" in body else "remove" if "remove" in body else "value"
    item: str = ""
    if op != "value":
        if "value" in body or ("add" in body and "remove" in body):
            return _deny(
                "send one of 'value', 'add' or 'remove' — not several", f"{path_key}: mixed forms"
            )
        if spec["type"] != "str_list":
            return _deny(
                f"'{op}' applies to a list of names, and {path_key} is not one — send its "
                "whole 'value'",
                f"{path_key}: {op} on {spec['type']}",
            )
        # Taken as sent, not stripped: a name is matched exactly on remove, and a stored entry
        # carrying surrounding whitespace must stay removable.
        item = body[op]
        if not isinstance(item, str) or not item.strip():
            return _deny(f"'{op}' must be a non-empty string", f"{path_key}: {op}={item!r}")

    # Validate value. The rules live in `config/edit_spec.py` because three other write
    # paths need exactly these ones — see that module for why they are one function. An item
    # is validated alone here (its type and, for a pattern list, its regex); the list it makes
    # is validated again inside the transaction, where it is known.
    try:
        if op == "value":
            value = coerce_edit_value(path_key, value, spec)
        else:
            coerce_edit_value(path_key, [item], {**spec, "max_items": 1})
    except ConfigValueError as exc:
        return _deny(str(exc), exc.resources, exc.status)

    def _apply(data: dict) -> None:
        # `value` becomes what this write stores — the value sent, or the list an `add`/`remove`
        # makes of what is stored now — and the live-apply steps after the transaction read it.
        nonlocal value
        current = _value_in_effect(path_key)
        if op == "value" and spec["type"] in _DOCUMENT_TYPES:
            # 🔴 A WHOLE DOCUMENT IS WRITTEN ONLY OVER THE COPY IT WAS BUILT FROM. The page builds
            # this list from what it read; another tab, the CLI or the gateway may have saved
            # since, and replacing that newer list with this one would erase the change without a
            # word. Inside the transaction, so no writer can land between this comparison and the
            # write, and before the consent check: a stale write is refused whatever its
            # direction, and asking the owner to consent to one would be asking about the wrong
            # list.
            stale = stale_write_refusal(request, current, what=path_key)
            if stale is not None:
                raise RefusedInConfigTransaction(
                    stale, audit=_audit(refusal_outcome(stale), path_key)
                )
        elif op != "value":
            names = [n for n in current if isinstance(n, str)] if isinstance(current, list) else []
            if op == "add":
                value = names if item in names else [*names, item]
            else:
                value = [n for n in names if n != item]
            try:
                value = coerce_edit_value(path_key, value, spec)
            except ConfigValueError as exc:
                raise RefusedInConfigTransaction(
                    web.json_response({"error": str(exc)}, status=exc.status),
                    audit=_audit("denied", exc.resources or str(exc)),
                ) from exc

        # 🔴 A WRITE THAT LOOSENS A SECURITY SETTING NEEDS THE OWNER'S CONSENT ON THE WIRE, not
        # only in a dialog. The Settings hub's YOLO tile turned YOLO on ~40 ms after one click
        # because the panel's dialog was the only gate and a second writer never called it (#3596,
        # which closed that for YOLO alone). Any field holding a `SecurityControl` answers
        # `400 confirmation_required` without `confirm: true`, and the refusal carries the consent
        # sentence, so a surface that never heard the field was sensitive still asks the right
        # question. Tightening never needs it: revoking a grant is the direction a broken or
        # confused client must always be able to take.
        #
        # Inside the transaction, and against the value IN EFFECT (defaults included): "is this
        # looser?" is a question about what is stored at the moment of the write, and a check
        # before the lock could compare against a value a concurrent write has already replaced.
        # The same value is what the question names as the one being changed from.
        #
        # A record that the owner was asked, not authorization — anything holding the owner's
        # session can send the flag. The authorization half is `app_write_refusal` above, and,
        # for a write that makes signing in less strict, a recent sign-in: a session left signed
        # in must not be able to open the password door or drop the code (`owner_presence`).
        # Asked first, since there is no consent to ask of a device that cannot show it is you.
        if loosens_sign_in(path_key, spec, current=current, new=value):
            refused = require_owner_presence(request, ACTION_SIGN_IN_SETTING)
            if refused is not None:
                raise RefusedInConfigTransaction(refused)
        loosening = unconsented_loosening(path_key, spec, current=current, new=value, body=body)
        if loosening is not None:
            raise RefusedInConfigTransaction(
                consent_required(
                    path_key,
                    loosening.consent,
                    title=LOOSEN_TITLE,
                    change=loosening.change,
                    caution=loosening.caution,
                ),
                audit=_audit("denied", f"{path_key}: loosening without confirm"),
            )

        # Walk the dotted path, creating intermediate objects — supports any depth
        # (e.g. the 1-part `auto_update`, 2-part `agent.yolo`, 3-part
        # `dashboard.terminal.persist`). Every non-leaf segment must be an object. A refusal
        # raised here aborts the transaction, so nothing the walk created is written.
        parts = path_key.split(".")
        cursor = data
        for seg in parts[:-1]:
            child = cursor.setdefault(seg, {})
            if not isinstance(child, dict):
                raise RefusedInConfigTransaction(
                    web.json_response(
                        {"error": f"config section '{seg}' is not an object"}, status=500
                    ),
                    audit=_audit("error", f"{path_key}=section_not_dict"),
                )
            cursor = child
        cursor[parts[-1]] = value

    # Through the config transaction, whose write goes through `atomic_write` — the post-write
    # hook there is the ONE seam time-travel's debounced committer subscribes to. This used to go
    # through a JSON writer that did its own mkstemp+rename, and with that bypass every config
    # change made from Settings landed on disk without reaching the `config` state-history root,
    # so "roll back my settings" had nothing to roll back to.
    # A YOLO write is a change to the approval posture: its config write, its audit and its live
    # change happen under the posture lock (`DashboardState.posture_lock`), so two of them back to
    # back, or one beside the chat's mode switch, land on disk, live and in the log in one order.
    state = request.app.get("state")
    yolo = path_key == "agent.yolo"
    async with state.posture_lock if yolo and state is not None else contextlib.nullcontext():
        _end_yolo_first(state, path_key, value)
        try:
            await mutate_config_async(_apply)
        except RefusedInConfigTransaction as stopped:
            return stopped.answer()
        except ConfigWriteError as exc:
            _log_sel("error", f"{path_key}={type(exc).__name__}")
            return config_write_refusal(exc)
        except OSError:
            _log_sel("error", f"{path_key}=write_failed")
            return web.json_response({"error": "failed to write config file"}, status=500)

        _log_sel("success", f"{path_key}={value}")
        if yolo:
            await _apply_yolo_live(state, value)

    # The owner turning the Git push switch on or off is a security event of its own, so the
    # security log names it as one, not only as a config write.
    if path_key == "security.allow_git_push":
        from personalclaw.branch_publish import log_change

        log_change(value is True, caller="dashboard:config", source="dashboard")

    # An open chat reads `voice.*` once and keeps it, so it is told (the ``refresh`` frame naming
    # ``voice``) and reads again: a hands-free phrase removed here must stop firing in a chat that
    # is already listening, and one added must start.
    if path_key.startswith("voice."):
        state = request.app.get("state")
        if state is not None:
            state.push_refresh("voice")

    _mark_explain_asked(path_key, app_name)

    # Every window reads the buddy's policy once and follows it (#3901), so a buddy knob's write
    # tells the owner's sockets it may have changed, and each reads it again.
    if path_key.startswith("buddy."):
        from personalclaw import buddy_policy

        buddy_policy.announce(request.app.get("state"))

    # Log level carries a live side effect — the same one POST /api/logs/level
    # applies — so set every logger + handler now. Without this, the Agent-defaults
    # row only persisted the key and the change took effect at the next restart,
    # diverging from the Diagnostics control that writes the identical key live.
    if path_key == "agent.log_level":
        try:
            from personalclaw.dashboard.handlers.updates import apply_log_level  # noqa: F811

            apply_log_level(value)
        except Exception:
            logger.warning("Failed to apply log level live after config patch", exc_info=True)

    # Orchestrator skill toggle: generate the always-loaded routing skill when
    # enabled, or remove it (incl. the pre-rename conductor/ dir) when disabled —
    # so the single-field toggle actually takes effect (the FE patches via this
    # endpoint, not the PUT handler).
    if path_key == "agent.orchestrator_skill":
        try:
            from personalclaw.skills import SkillsLoader  # noqa: F811

            if value:
                from personalclaw.dashboard.handlers.agents import _regen_orchestrator  # noqa: F811

                _regen_orchestrator()
            else:
                import shutil

                for legacy in ("orchestrator", "conductor"):
                    d = SkillsLoader()._dir / legacy
                    if d.is_dir():
                        shutil.rmtree(d, ignore_errors=True)
        except Exception:
            logger.exception("Failed to apply orchestrator skill toggle")

    # Live-apply LAN discovery: start or stop the mDNS advertiser to
    # match the new value. Without this the toggle would be a control that needs a gateway
    # restart to mean anything — and worse, the status route beside it would keep reporting
    # the old reality while the switch read "on".
    if path_key in ("companion.discovery_enabled", "companion.instance_name"):
        try:
            from personalclaw.companion import discovery as _discovery  # noqa: F811

            _discovery.reconcile()
        except Exception:
            logger.exception("Failed to apply the LAN discovery setting")

    # Converge the Self-QA commit watcher the moment the toggle or the
    # watched path changes, mirroring the startup reconcile. Without this the switch would need a
    # gateway restart to mean anything, and the trigger list beside it would keep showing the old
    # reality while the control read "on" — the same defect the LAN-discovery hook above fixes.
    if path_key.startswith("agent.self_qa."):
        try:
            from personalclaw.config.loader import config_dir as _config_dir
            from personalclaw.selfqa.install import reconcile as _reconcile_selfqa
            from personalclaw.triggers.store import TriggerStore as _TriggerStore

            _reconcile_selfqa(_TriggerStore(base_dir=_config_dir()))
        except Exception:
            logger.exception("Failed to apply the Self-QA companion setting")

    # Live-apply tool-output projection rules so an edit takes effect
    # immediately (no restart) — mirrors the startup install into the projection engine.
    if path_key == "tools.projection_rules":
        try:
            from personalclaw.tool_providers import projection  # noqa: F811

            projection.set_user_rules(
                [
                    projection.ProjectionRule(
                        name=r.get("name", ""),
                        match_regex=r.get("match_regex", ""),
                        strategy=r.get("strategy", "log"),
                        head=int(r.get("head", 0) or 0),
                        tail=int(r.get("tail", 0) or 0),
                        keep=str(r.get("keep", "") or ""),
                        skip=str(r.get("skip", "") or ""),
                        count=str(r.get("count", "") or ""),
                    )
                    for r in (value or [])
                ]
            )
        except Exception:
            logger.exception("Failed to live-apply projection rules")

    full = AppConfig.load().to_dict()
    # The answer is a READ of the config, so an app gets the scope the GET gives it: without
    # this, writing the one setting it declared handed back every other setting too.
    if app_name:
        full = _declared_settings(full, _app_config_fields(app_name))
    return web.json_response(_with_revisions(full))


# ── Incident kill switch ───────────────────────────────────────────────


async def api_incident(request: web.Request) -> web.Response:
    """GET /api/incident — current state. POST /api/incident — activate.

    POST body: ``{reason: str}``. The owner's start needs one of 1 to 200 characters: without one
    it answers ``400 incident_reason_required`` and changes nothing. An app's stop always engages:
    an empty reason is recorded as "(no reason given)" and a longer one is cut to 200 characters
    ending in "..." (``incident.activate``). Who started it is recorded: an app's
    call (``request["app"]``, set by its token) as ``app`` with its name, else ``owner``.
    Activation is SEL-audited and suspends all unattended work within one poll interval;
    interactive chat is untouched. Both answer who started it and what it has held back
    (``suppressed``, by counter); all three are empty while it is off.
    """
    from personalclaw.guardrails import incident as _incident

    if request.method == "GET":
        st = _incident.get_incident()
    else:
        body = await json_object_body(request)
        reason = str(body.get("reason", "") or "") if isinstance(body, dict) else ""
        app = str(request.get("app") or "")
        try:
            st = _incident.activate(reason, by="app" if app else "owner", app=app)
        except _incident.IncidentReasonRequired as exc:
            return json_error("incident_reason_required", message=str(exc), status=400)
    return web.json_response(
        {
            "active": st.active,
            "reason": st.reason,
            "started_at": st.started_at,
            "activated_by": st.activated_by,
            "app": st.app,
            "suppressed": st.suppressed,
        }
    )


async def api_incident_resume(request: web.Request) -> web.Response:
    """POST /api/incident/resume — turn incident mode OFF.

    Resume is EXPLICIT: requires ``{confirm: true}`` so a stray request can't silently re-enable
    unattended work. SEL-audited. It answers the incident's line in the history (``incident``,
    null when none was active) and whether it was written (``recorded``, with ``why`` when not,
    ``""`` when it was): a line that cannot be written never stops a Resume.
    """
    from personalclaw.guardrails import incident as _incident

    body = await json_object_body(request)
    if not confirm_granted(body):
        return web.json_response({"error": 'resume requires {"confirm": true}'}, status=400)
    done = _incident.resume(by="owner")
    return web.json_response(
        {
            "active": done.state.active,
            "incident": done.incident,
            "recorded": done.recorded,
            "why": done.why,
        }
    )


async def api_incidents(request: web.Request) -> web.Response:
    """GET /api/incidents — every incident in the history, newest first, 20 a page, each with its
    newest note: ``{items, next_cursor}``, ``?cursor=`` the page after. Owner only."""
    from personalclaw.guardrails import incident as _incident

    items, cursor = _incident.history(str(request.query.get("cursor", "") or ""))
    return web.json_response({"items": items, "next_cursor": cursor or None})


async def api_incident_note(request: web.Request) -> web.Response:
    """POST /api/incidents/{id}/note — the owner's note on a past incident: ``{note}``, 1 to 4,000
    characters, kept as data and never handed to an agent. ``201`` with the note's line, ``404
    incident_not_found`` for an id the history does not hold. Owner only; SEL-audited."""
    from personalclaw.guardrails import incident as _incident

    body = await json_object_body(request)
    note = str(body.get("note", "") or "") if isinstance(body, dict) else ""
    try:
        line = _incident.add_note(request.match_info["id"], note)
    except _incident.NoteRefused as exc:
        return json_error("invalid_request", message=str(exc), status=400)
    except (OSError, ValueError):
        # The note wasn't kept (the history couldn't be read or written): the log keeps why, which
        # can name a path or be a codec's words, and an answer carries no error's text.
        logger.warning("could not keep an incident note", exc_info=True)
        return json_error("incident_history_unwritten", message=INCIDENT_NOTE_UNWRITTEN, status=503)
    if line is None:
        return json_error(
            "incident_not_found", message="No incident in the history has that id.", status=404
        )
    return web.json_response(
        {
            "v": line["v"],
            "type": line["type"],
            "id": line["id"],
            "incident": line["incident"],
            "note": line["note"],
            "at": line["at"],
        },
        status=201,
    )


async def api_project_trust(request: web.Request) -> web.Response:
    """GET /api/guardrails/project-trust — the whole store;
    POST /api/guardrails/project-trust — record a Trust/Preview decision.

    POST body: ``{dir: str, trusted: bool}``. ``trusted=true`` is the explicit **Trust**
    (the folder may run/write project scripts); ``trusted=false`` keeps **Preview**
    (read-only). Recording is SEL-audited and keyed by the RESOLVED directory.
    """
    from personalclaw.guardrails import project_trust as _pt

    if request.method == "GET":
        return web.json_response({"projects": _pt._read_store()})
    body = await json_object_body(request)
    if not isinstance(body, dict):
        body = {}
    directory = str(body.get("dir", "") or "").strip()
    if not directory:
        return web.json_response({"error": "dir is required"}, status=400)
    trusted = require_bool(body, "trusted")
    # A folder's trust request is listed as an ask waiting on you (``waiting``), and this is its
    # answer: only you give it, never an agent's tool nor an app (`approval_answer`), as at every
    # door to an ask. The sign-in in front of this route already keeps every other caller out;
    # this is the door's own rule behind it.
    refused = approval_answer.forbidden(
        request, what=f"folder:{_pt.resolve_dir(directory)}", asked_by=""
    )
    if refused is not None:
        return refused
    record = _pt.record_project_trust(directory, trusted=trusted)
    return web.json_response({"dir": _pt.resolve_dir(directory), **record})


# ── Provider health view ───────────────────────────────────────────────


async def api_models_health(request: web.Request) -> web.Response:
    """GET /api/models/health — derived per-provider health (breaker state, latency
    percentiles, failure-mode distribution) from the model-call audit + breakers.

    Derived, not collected: reads ``model_calls.jsonl`` + in-memory breaker state,
    no telemetry infrastructure."""
    from personalclaw.guardrails.health import provider_health

    return web.json_response(await asyncio.to_thread(provider_health))


# ── Local token bootstrap (Electron / local apps) ─────────────────────


async def api_token_local(request: web.Request) -> web.Response:
    """GET /api/token/local — issue a token for the CLI, a script or a local app.

    Requires a per-session secret written to ~/.personalclaw/.local_secret at
    gateway startup. Only processes on the same machine can read the file.
    Secret passed via ``X-Local-Secret`` header (not query string, to avoid
    leaking in logs).

    ``?ttl=`` names the lifetime — ``30m``, ``20h``, ``7d``, at most 90 days. Without it the
    token lasts :data:`DEFAULT_TOKEN_TTL_SECS`, 20 hours, ``personalclaw token``'s default. A
    ``ttl`` longer than 90 days is refused (``400 token_ttl_too_long``, with the sentence naming
    the limit and why), and one that is not a duration is refused too (``400
    token_ttl_invalid``): each used to be answered with a token of some OTHER lifetime — a year
    was reachable by asking, and ``ttl=3600`` quietly got the default. The reply says when the
    token stops working (``expires_at``) and until when it can still be opened as a link to sign
    a browser in (``open_within``), so every caller can tell its user. A session store that can't
    be read or parsed signs no token in (``503 session_store_unread``, naming the file and the
    error class), and ``personalclaw token`` exits non-zero with that sentence. ``?for=window`` is
    the desktop app's only way in for its own windows, so on that store it still signs the window
    in, in memory only: nothing is written, the window can't be signed out until the file is
    fixed, and the sign-in is gone at the next restart.
    """
    import personalclaw.dashboard.handlers as _h  # noqa: F811

    if not _h.is_loopback(request.remote or ""):
        await sel_log_async(
            _sel().log_api_access,
            caller=request.remote or "unknown",
            operation="token.local",
            outcome="denied",
            source="local-bootstrap",
            resources="non-loopback",
        )
        return web.json_response({"error": "loopback only"}, status=403)

    expected = request.app.get("local_secret", "")
    if not expected:
        return web.json_response({"error": "not available"}, status=503)
    provided = request.headers.get("X-Local-Secret", "")
    if not provided or not hmac.compare_digest(expected, provided):
        await sel_log_async(
            _sel().log_api_access,
            caller=request.remote or "unknown",
            operation="token.local",
            outcome="denied",
            source="local-bootstrap",
            resources="invalid-secret",
        )
        return web.json_response({"error": "invalid secret"}, status=403)
    window = request.query.get("for") == "window"
    ttl = DEFAULT_TOKEN_TTL_SECS
    ttl_param = request.query.get("ttl", "")
    if ttl_param:
        parsed = parse_duration(ttl_param)
        longest = WINDOW_MAX_TTL_SECS if window else MAX_SESSION_TTL_SECS
        if parsed is None or parsed > longest:
            await sel_log_async(
                _sel().log_api_access,
                caller=request.remote or "unknown",
                operation="token.local",
                outcome="denied",
                source="local-bootstrap",
                resources="ttl-invalid" if parsed is None else "ttl-too-long",
            )
            if parsed is None:
                return json_error(
                    "token_ttl_invalid", message=lifetimes.unreadable(ttl_param), status=400
                )
            too_long = (
                "The desktop window's sign-in can last at most 30 days. Ask for 30d or less."
                if window
                else lifetimes.too_long(parsed)
            )
            return json_error("token_ttl_too_long", message=too_long, status=400)
        ttl = parsed
    if window:
        return await _window_sign_in(request, expected, ttl if ttl_param else 0)
    from personalclaw.dashboard.session_store import sessions_path, unread_store

    unread = unread_store()
    if unread:
        # Refused before the mint, so nothing is signed in or written, and the file stays as it is.
        logger.warning(
            "session store %s couldn't be read (%s): no token issued", sessions_path(), unread
        )
        await sel_log_async(
            _sel().log_api_access,
            caller=request.remote or "unknown",
            operation="token.local",
            outcome="denied",
            source="local-bootstrap",
            resources="store-unread",
        )
        sentence = STORE_UNREAD_FOR_TOKEN.format(path=sessions_path(), why=unread)
        return json_error(ERR_STORE_UNREAD, message=sentence, status=503)
    minted = mint_session("local-app", ttl, issuer=ISSUER_TOKEN)
    await sel_log_async(
        _sel().log_api_access,
        caller=request.remote or "unknown",
        operation="token.local",
        outcome="success",
        source="local-bootstrap",
        resources="token-issued",
    )
    return web.json_response(
        {
            "token": minted.token,
            "expires_in": minted.lifetime_secs,
            "expires_at": minted.expires_at,
            "open_within": minted.open_within_secs,
        }
    )


#: The longest sign-in the window door mints: what the desktop asks of the token door today.
WINDOW_MAX_TTL_SECS = 30 * 24 * 3600


async def _window_sign_in(request: web.Request, local_secret: str, ttl: int) -> web.Response:
    """``GET /api/token/local?for=window`` — the desktop app's own window, signed in.

    A browser's bound sign-in (``sign_in_pair``) under its own door, ``window``: counted as a
    browser, answered with its pair, which the app's main process adds to the window's requests.
    It lasts the ``?ttl=`` the app asks for, up to :data:`WINDOW_MAX_TTL_SECS`, as the token door
    answers it today, else a browser sign-in's (``auth.session_ttl``). Settings → Devices & Access
    → Devices lists it as the desktop app whatever its User-Agent: the app sends none of its own.
    It records which gateway start minted it, so its started-by proof (``owner_presence``) lasts
    that start only.
    """
    from personalclaw.dashboard.session_store import ISSUER_WINDOW
    from personalclaw.dashboard.sign_in_pair import started_by_digest
    from personalclaw.dashboard.token_auth import browser_session_ttl, client_of

    ttl = ttl or browser_session_ttl()
    device = client_of(request)
    device.kind, device.name = "desktop", "PersonalClaw desktop app"
    minted = mint_session(
        "owner",
        ttl,
        issuer=ISSUER_WINDOW,
        device=device,
        bound=True,
        started_by=started_by_digest(local_secret),
    )
    await sel_log_async(
        _sel().log_api_access,
        caller=request.remote or "unknown",
        operation="token.local",
        outcome="success",
        source="local-bootstrap",
        resources="window-signed-in",
    )
    return web.json_response(
        {
            "token": minted.token,
            "pair": minted.pair,
            "expires_in": minted.lifetime_secs,
            "expires_at": minted.expires_at,
        },
        headers={"Cache-Control": "no-store"},
    )


# ── Session workspace (Orchestrated Chat) ────────────────────────────


async def api_session_agents_list(request: web.Request) -> web.Response:
    """GET /api/sessions/{id}/agents — list sub-agent results for a session.

    Resolves the PARENT session first (#2940), with the same predicate and the same
    ``session_not_found`` code ``GET /api/sessions/{key}`` already answers: ``list_results``
    returns ``[]`` for any id whose workspace directory is absent, so a mistyped or deleted
    session read as a real one that has run no sub-agents.
    """
    from personalclaw.dashboard.handlers.sessions import _session_exists

    session_id = request.match_info["id"]
    if not _session_exists(request.app["state"], session_id):
        return json_error("session_not_found", status=404)
    from personalclaw.session_workspace import list_results  # noqa: F811

    results = list_results(session_id)
    await sel_log_async(
        _sel().log_api_access,
        caller=request.get("user", "dashboard"),
        operation="session.agents.list",
        outcome="ok",
        source="dashboard",
        resources=session_id,
    )
    return web.json_response({"results": results})


async def api_session_agent_result(request: web.Request) -> web.Response:
    """GET /api/sessions/{id}/agents/{agent_id} — read sub-agent result."""
    session_id = request.match_info["id"]
    agent_id = request.match_info["agent_id"]
    from personalclaw.session_workspace import read_result  # noqa: F811

    content = read_result(session_id, agent_id)
    if not content:
        return web.json_response({"error": "not found"}, status=404)
    from personalclaw.security import redact_credentials, redact_exfiltration_urls  # noqa: F811

    content, _ = redact_exfiltration_urls(content)
    content, _ = redact_credentials(content)
    await sel_log_async(
        _sel().log_api_access,
        caller=request.get("user", "dashboard"),
        operation="session.agent.result",
        outcome="ok",
        source="dashboard",
        resources=f"{session_id}/{agent_id}",
    )
    return web.json_response({"agent_id": agent_id, "content": content})


async def api_session_agent_stream(request: web.Request) -> web.StreamResponse:
    """GET /api/sessions/{id}/agents/{agent_id}/stream — SSE stream of result file."""
    session_id = request.match_info["id"]
    agent_id = request.match_info["agent_id"]
    await sel_log_async(
        _sel().log_api_access,
        caller=request.get("user", "dashboard"),
        operation="session.agent.stream",
        outcome="ok",
        source="dashboard",
        resources=f"{session_id}/{agent_id}",
    )
    from personalclaw.session_workspace import result_path  # noqa: F811

    path = result_path(session_id, agent_id)
    resp = web.StreamResponse()
    resp.content_type = "text/event-stream"
    resp.headers["Cache-Control"] = "no-cache"
    await resp.prepare(request)

    last_pos = 0
    from personalclaw.security import redact_credentials, redact_exfiltration_urls  # noqa: F811

    for _ in range(1200):  # 20 min max
        # Not past the stop: a stream that waits for the server to cancel it holds the stop.
        if shutdown_event.is_set():
            break
        try:
            if path.exists():
                content = path.read_text(encoding="utf-8")
                if len(content) > last_pos:
                    chunk = content[last_pos:]
                    last_pos = len(content)
                    chunk, _ = redact_exfiltration_urls(chunk)
                    chunk, _ = redact_credentials(chunk)
                    await resp.write(f"data: {json.dumps(chunk)}\n\n".encode())
            # Check if the subagent is done.
            state: DashboardState = request.app["state"]
            if state.subagents:
                info = state.subagents.get(agent_id)
                if info and info.done:
                    await resp.write(b"event: done\ndata: {}\n\n")
                    break
        except (ConnectionResetError, ClientConnectionResetError):
            break
        await asyncio.sleep(1)
    return resp


async def api_logout(request: web.Request) -> web.Response:
    """POST /api/logout — sign every dashboard session out, everywhere.

    Called by ``personalclaw logout`` and ``personalclaw auth revoke --all``. Requires
    loopback + local secret (same auth as /api/token/local) to prevent unauthorized
    revocation. Each device's next request is told that every device was signed out, and when.
    An ending the store could not save is answered ``503 sign_out_unsaved``.
    """
    import personalclaw.dashboard.handlers as _h  # noqa: F811
    from personalclaw.dashboard.token_auth import revoke_all_sessions  # noqa: F811

    if not _h.is_loopback(request.remote or ""):
        await sel_log_async(
            _sel().log_api_access,
            caller=request.remote or "unknown",
            operation="logout",
            outcome="denied",
            source="cli",
            resources="non-loopback",
        )
        return web.json_response({"error": "loopback only"}, status=403)

    expected = request.app.get("local_secret", "")
    provided = request.headers.get("X-Local-Secret", "")
    if not expected or not provided or not hmac.compare_digest(expected, provided):
        await sel_log_async(
            _sel().log_api_access,
            caller=request.remote or "unknown",
            operation="logout",
            outcome="denied",
            source="cli",
            resources="invalid-secret",
        )
        return web.json_response({"error": "invalid secret"}, status=403)

    saved = revoke_all_sessions()
    await sel_log_async(
        _sel().log_api_access,
        caller=request.remote or "unknown",
        operation="logout",
        outcome="success" if saved else "partial",
        source="cli",
        resources="all-sessions-revoked",
    )
    if not saved:
        from personalclaw.dashboard.session_store import sign_out_unread

        return json_error("sign_out_unsaved", message=sign_out_unread(), status=503)
    return web.json_response({"ok": True})
