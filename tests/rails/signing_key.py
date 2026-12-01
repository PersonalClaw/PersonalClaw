"""The Android release key's two secrets, and the one chain of calls that may pass them.

The key lives in the android-signing environment as two secrets. A called workflow receives only
the secrets its caller passes, so the release passes both, by name, down the two calls that reach
android-apk.yml's ``sign`` (the one job that names android-signing): release.yml's ``artifacts``
call of release-artifacts.yml, and that workflow's ``android`` call of android-apk.yml. Their
values resolve only in a job that names the environment, which deploys from a ``v*`` tag alone, so
passing them gives no other job, and no branch dispatch, a value. The rails that hold the release
and the rehearsal to publishing nothing take this chain, and nothing wider, as no publishing grant.

The behaviour this bets on, from GitHub's "Reusing workflows" page (environment secrets in a
reusable workflow): "The caller workflow must still pass the secret"; "You can pass a secret by
name even if it only exists in the environment"; "The job that sets ``environment`` receives the
environment secret's value"; and "If the caller workflow doesn't pass an environment secret, the
secret resolves to an empty string in the reusable workflow. The workflow run doesn't show an
error." The caller's own ``${{ secrets.NAME }}`` reads empty (its job names no environment and the
repository holds no secret of either name), so the key reaches ``sign`` only if the environment's
value is what that job reads. No rail can show that at run time: ``sign`` failing red when the key
arrives empty is the check that does, on every tag run.
"""

from __future__ import annotations

#: The key's android-signing secrets, by name.
SECRETS = frozenset({"ANDROID_KEYSTORE_B64", "ANDROID_KEYSTORE_PASSWORD"})

#: ``(caller workflow, its job)``: the workflow that call reaches, on the way to ``sign``.
CHAIN = {
    ("release.yml", "artifacts"): "release-artifacts.yml",
    ("release-artifacts.yml", "android"): "android-apk.yml",
}


def passes_only_the_key(workflow: str, job_name: str, job: dict) -> bool:
    """Whether *job* is a call on :data:`CHAIN` whose ``secrets:`` passes the key's two secrets,
    each by its own name, and nothing else."""
    if (workflow, job_name) not in CHAIN:
        return False
    target = str(job.get("uses") or "").split("@", 1)[0].rsplit("/", 1)[-1]
    passed = job.get("secrets")
    if target != CHAIN[workflow, job_name] or not isinstance(passed, dict):
        return False
    return set(passed) == SECRETS and all(
        str(value).replace(" ", "") == "${{secrets.%s}}" % name for name, value in passed.items()
    )
