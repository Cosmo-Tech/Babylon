"""Entry point of the Kubernetes Job created by the API: `python -m babylon_api.worker`.

One Job = one operation = one process. This is why the `Environment` singleton is not a
problem here: nobody else runs in this process.

Input:  env BABYLON_OPERATION = {"operation": "apply" | "destroy", "request": {...}}
        (the validated API request, as JSON; no secret inside: secrets come from env/envFrom).
Output: a short JSON summary written to the container termination message
        (/dev/termination-log, read back by the API), and exit code 0 (success) / 1 (failure).
"""

import json
import logging
import os
import sys
import tempfile
from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager, nullcontext
from pathlib import Path

from kubernetes import client

from Babylon.commands.macro.helpers.resources import default_deleters, default_deployers
from Babylon.core import ApplyOptions, BabylonError, Deleter, Deployer, DestroyOptions
from Babylon.core import apply as core_apply
from Babylon.core import destroy as core_destroy
from Babylon.utils.environment import Environment
from Babylon.utils.kube import load_kubernetes_config
from babylon_api.lock import tenant_lock
from babylon_api.repository import prepare_checkout
from babylon_api.schemas import ApplyRequest, DestroyRequest

logger = logging.getLogger("babylon_api.worker")

OPERATION_ENV = "BABYLON_OPERATION"
OPERATION_ID_ENV = "BABYLON_OPERATION_ID"  # lock holder identity
LOCK_NAMESPACE_ENV = "BABYLON_LOCK_NAMESPACE"  # namespace of the API and its Jobs = the tenant; the Leases live there
LOCK_DURATION_ENV = "BABYLON_LOCK_DURATION"  # seconds, > Job deadline
RESULT_PATH_ENV = "BABYLON_RESULT_PATH"

# (context, tenant) -> context manager holding the lock
LockFactory = Callable[[str, str], AbstractContextManager]
DEFAULT_RESULT_PATH = "/dev/termination-log"
MAX_RESULT_BYTES = 4096  # Kubernetes truncates termination messages above 4 KiB
MAX_ERROR_CHARS = 300


def _short(message: str | None) -> str | None:
    if message is None or len(message) <= MAX_ERROR_CHARS:
        return message
    return message[: MAX_ERROR_CHARS - 3] + "..."


def run(
    payload: dict,
    workdir: Path,
    environ: Mapping[str, str] | None = None,
    deployers: Mapping[str, Deployer] | None = None,
    deleters: Mapping[str, Deleter] | None = None,
    lock: LockFactory | None = None,
) -> dict:
    """Validate the payload again, take the tenant lock, fetch the repository, run the operation.

    Raises BabylonError / ValueError (pydantic) for a bad payload or repository,
    OperationInProgressError when another operation holds the tenant lock.
    """
    operation = payload.get("operation")
    schema = {"apply": ApplyRequest, "destroy": DestroyRequest}.get(operation)

    if schema is None:
        raise ValueError(f"unknown operation {operation!r}")

    # Defense in depth: Job environment variables may have been modified, so validate
    # the request independently rather than trusting the payload.
    request = schema.model_validate(payload.get("request"))

    tenant = (os.environ if environ is None else environ).get(LOCK_NAMESPACE_ENV)
    if not tenant:
        raise ValueError(f"{LOCK_NAMESPACE_ENV} is not set: unknown tenant")

    # The lock is taken before anything else (validation excepted) and released even on error.
    with lock(request.context, tenant) if lock else nullcontext():
        return _execute(operation, request, tenant, workdir, environ, deployers, deleters)


def _execute(operation, request, tenant, workdir, environ, deployers, deleters) -> dict:
    # The local state is a throw-away copy (the pod disk is lost); the real state is the Kubernetes Secret.
    Environment().state_dir = workdir / "state"

    # `include` is always explicit (request.resources): webapp is never part of an API operation,
    # even when the repository contains a WebApp manifest or the state a webapp.
    common = dict(
        context=request.context,
        tenant=tenant,
        include=request.resources,
        exclude=(),
        fail_fast=True,
        force_remote=True,
    )

    if operation == "apply":
        checkout = prepare_checkout(
            url=str(request.repository.url),
            ref=request.repository.ref,
            dest=workdir / "repo",
            deploy_dir=request.deploy_dir,
            variable_files=request.variable_files,
            environ=environ,
        )
        options = ApplyOptions(deploy_dir=checkout.deploy_dir, variable_files=checkout.variable_files, **common)

        result = core_apply(Environment(), options, deployers if deployers is not None else default_deployers())
        resources = [{"resource": r.resource, "file": r.file, "status": r.status, "error": _short(r.error)} for r in result.resources]

        return {
            "status": "succeeded" if result.succeeded else "failed",
            "operation": operation,
            "commit": checkout.commit,
            "resources": resources,
        }

    # destroy: everything it needs is in the state Secret, no repository and no variables.
    # confirm=None: the confirmation is `confirm: true` in the HTTP request, already validated.
    deleters = deleters if deleters is not None else _api_deleters()

    result = core_destroy(Environment(), DestroyOptions(variable_files=(), **common), deleters, confirm=None)

    resources = [{"resource": r.resource, "id": r.resource_id, "status": r.status, "error": _short(r.error)} for r in result.resources]

    return {"status": "succeeded" if result.succeeded else "failed", "operation": operation, "resources": resources}


def workspace_provider(state: dict) -> str:
    """Dataviz provider recorded at deploy time. Empty means Power BI (same default as the CLI)."""

    return (state.get("services", {}).get("postgres", {}).get("provider") or "powerbi").strip().lower()


def only_internal_postgres(delete_workspace: Deleter) -> Deleter:
    """Babylon API v1 only handles workspaces on the in-cluster PostgreSQL (Superset).

    Power BI workspaces use an external Azure PostgreSQL whose host comes from variables.yaml:
    without a repository it cannot be resolved, so refuse clearly instead of guessing a wrong host.
    """

    def guarded(state: dict) -> None:
        provider = workspace_provider(state)
        if provider != "superset":
            raise BabylonError(f"workspace provider '{provider}' (external PostgreSQL) is not supported by Babylon API, use the CLI")
        delete_workspace(state)

    return guarded


def _api_deleters() -> dict[str, Deleter]:
    deleters = dict(default_deleters())
    deleters["workspace"] = only_internal_postgres(deleters["workspace"])
    deleters.pop("webapp", None)  # never selected by the API, removed to be sure
    return deleters


def fit(summary: dict) -> str:
    """JSON of the summary, guaranteed to fit in a termination message."""

    text = json.dumps(summary, default=str)
    if len(text.encode()) <= MAX_RESULT_BYTES:
        return text

    reduced = {k: v for k, v in summary.items() if k != "resources"}
    reduced["error"] = _short(reduced.get("error")) or "result too large, see the Job logs"

    return json.dumps(reduced, default=str)[:MAX_RESULT_BYTES]


def write_result(text: str, environ: Mapping[str, str] | None = None) -> None:
    """Write the summary to the termination message, which the API reads back from the Job."""

    environ = os.environ if environ is None else environ
    try:
        Path(environ.get(RESULT_PATH_ENV, DEFAULT_RESULT_PATH)).write_text(text)
    except OSError:
        logger.warning("could not write the termination message (not running in Kubernetes?)")


def lock_from_env(environ: Mapping[str, str]) -> LockFactory | None:
    """The Lease lock configured by the Job (build_job). None outside a Job (local runs, tests)."""

    namespace, holder = environ.get(LOCK_NAMESPACE_ENV), environ.get(OPERATION_ID_ENV)

    if not namespace or not holder:
        return None

    duration = int(environ.get(LOCK_DURATION_ENV) or 3900)

    def factory(context: str, tenant: str) -> AbstractContextManager:
        load_kubernetes_config(environ=environ)
        return tenant_lock(client.CoordinationV1Api(), namespace, context, tenant, holder, duration)

    return factory


def main(environ: Mapping[str, str] | None = None) -> int:

    environ = os.environ if environ is None else environ
    raw_payload = environ.get(OPERATION_ENV)
    try:
        if not raw_payload:
            raise ValueError(f"{OPERATION_ENV} is not set")
        payload = json.loads(raw_payload)
        with tempfile.TemporaryDirectory(prefix="babylon-") as tmp:
            summary = run(payload, Path(tmp), environ=environ, lock=lock_from_env(environ))
    except (BabylonError, ValueError) as exc:  # bad payload, host refused, git failure, invalid paths...
        summary = {"status": "failed", "error": _short(f"{type(exc).__name__}: {exc}")}
    except SystemExit as exc:  # some Babylon helpers call sys.exit(): still report a readable result
        summary = {"status": "failed", "error": f"aborted by a fatal error (exit code {exc.code}), see the Job logs"}
    except Exception as exc:  # noqa: BLE001 - report anything, the Job must end with a readable result
        summary = {"status": "failed", "error": _short(f"{type(exc).__name__}: {exc}")}
    except Exception as exc:  # noqa: BLE001 - report anything, the Job must end with a readable result
        logger.exception("unexpected error")
        summary = {"status": "failed", "error": _short(f"{type(exc).__name__}: {exc}")}

    text = fit(summary)

    write_result(text, environ)
    print(text)  # also in `kubectl logs`
    return 0 if summary["status"] == "succeeded" else 1


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    sys.exit(main())
