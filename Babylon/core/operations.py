"""Babylon operations, shared by the CLI and the API.

Three problems of the CLI are handled here:

1. Environment: deployers read the shared Environment singleton. The caller passes it
   and the operation sets its context, tenant and variable files. One operation runs per
   process (a CLI command or an API Job), so nothing is saved or restored.

2. Errors: some helpers call sys.exit() when an error occurs. These exits are
   caught and reported as FAILED instead of stopping the whole process.

3. Results: each manifest gets a ResourceOutcome to report whether it succeeded,
   failed, or was skipped.
"""

from collections.abc import Callable, Mapping
from logging import getLogger
from pathlib import Path
from typing import Any

from Babylon.core.destroy import DestroyTarget, is_full_destroy, plan_destroy, resource_id
from Babylon.core.manifests import Manifest, load_manifests, plan_apply
from Babylon.core.models import (
    ApplyOptions,
    ApplyResult,
    DestroyOptions,
    DestroyOutcome,
    DestroyResult,
    ResourceOutcome,
    ResourceStatus,
)
from Babylon.core.selection import resolve_resources
from Babylon.utils.environment import Environment
from Babylon.utils.response import CommandResponse

logger = getLogger(__name__)

# A deployer deploys one manifest. Returning CommandResponse.fail() (or raising) means failure.
Deployer = Callable[[Manifest, Path], Any]


def _use_environment(env: Environment, options: ApplyOptions | DestroyOptions) -> None:
    """Point the Environment at this operation: the deployers and deleters read it."""
    env.set_context(options.context)
    env.set_environ(options.tenant)
    env.set_variable_files([Path(f) for f in options.variable_files])
    # Each operation starts from its own remote setting (a manifest or the local state may turn it on).
    # force_remote: in a pod the local disk is lost, the state must go to the Kubernetes Secret.
    env.force_remote = options.force_remote
    env.remote = options.force_remote


def _guarded(call: Callable[[], Any], name: str) -> tuple[Any, str | None]:
    """Run call(), turn sys.exit() and exceptions into an error message instead of crashing."""

    try:
        return call(), None
    except SystemExit as exc:
        return None, f"aborted by a fatal error (exit code {exc.code}), see logs"
    except Exception as exc:  # noqa: BLE001 - any SDK/API error becomes a failed resource
        logger.exception(f"  [bold red]✘[/bold red] {name}: {exc}")
        return None, f"{type(exc).__name__}: {exc}"


def _run_one(deployer: Deployer, manifest: Manifest, deploy_dir: Path) -> str | None:
    """Deploy one manifest. Returns an error message, or None on success."""

    ret, error = _guarded(lambda: deployer(manifest, deploy_dir), manifest.path.name)
    if error:
        return error
    if isinstance(ret, CommandResponse) and ret.has_failed():
        return "deployment reported a failure, see logs"
    return None


def apply(env: Environment, options: ApplyOptions, deployers: Mapping[str, Deployer]) -> ApplyResult:
    """Deploy the manifests of `options.deploy_dir`.

    With `options.fail_fast` (default), the first failure stops the run and the
    remaining manifests are reported as SKIPPED.

    Args:
        env: the Babylon Environment, set to this operation's context, tenant and variable files.
        options: explicit inputs.
        deployers: one deployer per resource kind.

    Raises:
        InvalidOptionsError: bad include/exclude, missing directory, unreadable manifest
            (raised before anything is deployed).
    """
    # 1. Validate and plan: no side effect yet.
    selected = resolve_resources(options.include, options.exclude)
    plan = plan_apply(load_manifests(options.deploy_dir), selected)

    # 2. Execute, one outcome per manifest.
    resources = []
    failed = False
    _use_environment(env, options)
    for manifest in plan:
        if options.fail_fast and failed:
            resources.append(
                ResourceOutcome(manifest.resource, manifest.path.name, ResourceStatus.SKIPPED, "previous resource failed")
            )
            continue
        error = _run_one(deployers[manifest.resource], manifest, Path(options.deploy_dir))
        failed = failed or bool(error)
        status = ResourceStatus.FAILED if error else ResourceStatus.SUCCEEDED
        resources.append(ResourceOutcome(manifest.resource, manifest.path.name, status, error))
    return ApplyResult(context=options.context, tenant=options.tenant, resources=tuple(resources))


# destroy

# A deleter deletes one resource and clears its id from the state it receives.
Deleter = Callable[[dict], Any]

# Receives the plan, returns True to go on. None means "already confirmed" (API).
Confirm = Callable[[list[DestroyTarget]], bool]


def _save_state(env: Environment, state: dict) -> None:
    """Persist the state after destroy: removed when everything is gone, updated otherwise.

    Same behaviour as the CLI (local file + Kubernetes secret when remote).
    """
    remote = bool(state.get("remote")) or env.force_remote
    if is_full_destroy(state):
        logger.info("  [dim]🗑 All resources cleared ! removing state...[/dim]")

        if not env.delete_state_in_local():
            logger.warning("  [yellow]⚠[/yellow] Could not delete the local state file, it may need manual cleanup.")

        if remote and not env.delete_state_in_kubernetes():
            logger.warning("  [yellow]⚠[/yellow] Could not delete the remote state secret, it may need manual cleanup.")
    else:
        logger.info("  [dim]↻ Partial destroy ! persisting updated state...[/dim]")
        env.store_state_in_local(state=state)
        if remote:
            env.store_state_in_kubernetes(state=state)


def destroy(
    env: Environment, options: DestroyOptions, deleters: Mapping[str, Deleter], confirm: Confirm | None = None
) -> DestroyResult:
    """Destroy the resources recorded in the state.

    Steps: load state -> plan (validation) -> confirm -> delete in DESTROY_ORDER -> save state.

    Args:
        env: the Babylon Environment, set to this operation's context, tenant and variable files.
        options: explicit inputs.
        deleters: one deleter per resource kind.
        confirm: called with the plan before deleting anything; returning False cancels.
            None = no question asked (the API confirms in the request itself).

    Raises:
        InvalidOptionsError: bad include/exclude, or a parent would be destroyed while a
            deployed child is kept (raised before the confirmation, nothing is deleted).
    """

    selected = resolve_resources(options.include, options.exclude)

    _use_environment(env, options)
    state = env.retrieve_state_func()
    plan = plan_destroy(state, selected)

    # Nothing deployed in the selection: no question, no deletion, state untouched.
    if not any(target.deployed for target in plan):
        skipped = [DestroyOutcome(target.resource, None, ResourceStatus.SKIPPED, "not deployed") for target in plan]
        return DestroyResult(options.context, options.tenant, resources=tuple(skipped), nothing_to_destroy=True, state=state)

    # Ask before deleting.
    if confirm is not None and not confirm(plan):
        return DestroyResult(options.context, options.tenant, cancelled=True, state=state)

    # Delete, one outcome per resource.
    resources = []
    failed = False
    for target in plan:
        if not target.deployed:
            outcome = DestroyOutcome(target.resource, None, ResourceStatus.SKIPPED, "not deployed")
        elif options.fail_fast and failed:
            outcome = DestroyOutcome(target.resource, target.resource_id, ResourceStatus.SKIPPED, "previous resource failed")
        else:
            _, error = _guarded(lambda t=target: deleters[t.resource](state), target.label)

            if not error and resource_id(state, target.resource):
                error = "still present in state after deletion, see logs"

            failed = failed or bool(error)
            status = ResourceStatus.FAILED if error else ResourceStatus.SUCCEEDED
            outcome = DestroyOutcome(target.resource, target.resource_id, status, error)

        resources.append(outcome)

    # Persist what really happened (also after a failure: deleted ids must not come back).
    _save_state(env, state)
    return DestroyResult(options.context, options.tenant, resources=tuple(resources), state=state)
