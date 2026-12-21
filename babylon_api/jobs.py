"""One Kubernetes Job per operation: build it, submit it, read its status back.

Why a Job and not a thread in the API pod?
- isolation: one process per operation, so the `Environment` singleton is never shared;
- an API restart does not kill a running deployment;
- logs, retries, timeout and cleanup are handled by Kubernetes (kubectl logs job/...).

The Job itself is the record of the operation: no database. Its labels carry the
operation id, and the worker writes its result in the container termination message.
"""

import json
import os
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Self

from kubernetes import client
from pydantic import BaseModel

from Babylon.core.errors import BabylonError

LABEL_MANAGED_BY = "app.kubernetes.io/managed-by"
MANAGED_BY = "babylon-api"
LABEL_OPERATION_ID = "babylon.cosmotech.com/operation-id"
LABEL_OPERATION = "babylon.cosmotech.com/operation"
LABEL_CONTEXT = "babylon.cosmotech.com/context"
LABEL_TENANT = "babylon.cosmotech.com/tenant"

WORK_DIR = "/work"
SA_NAMESPACE_FILE = Path("/var/run/secrets/kubernetes.io/serviceaccount/namespace")


class ApiConfigurationError(BabylonError):
    """The API itself is not configured (missing environment variable)."""


@dataclass(frozen=True)
class JobSettings:
    """Where and how Jobs are created. Read from the API pod environment."""

    namespace: str  # namespace of the Jobs (the API namespace)
    image: str  # same image as the API: it contains Babylon + babylon_api
    service_account: str  # identity of the worker (RBAC: Secrets/Jobs/... in tenant namespaces)
    secret_name: str | None = None  # optional Secret exposed as env (git token...)
    pull_secret: str | None = None  # optional docker-registry Secret to pull the image (private registry)
    node_selector: dict[str, str] | None = None  # same nodeSelector as the API pod (Helm values); None = scheduler default
    tolerations: list[dict] | None = None  # same tolerations as the API pod (Helm values); None = none
    active_deadline_seconds: int = 3600  # a stuck operation is killed after 1 hour
    ttl_seconds_after_finished: int = 86400  # Kubernetes deletes the Job (and its status) after 1 day

    @classmethod
    def from_env(cls) -> Self:
        namespace = current_namespace()
        image = os.environ.get("BABYLON_WORKER_IMAGE")

        missing = [name for name, value in (("BABYLON_API_NAMESPACE", namespace), ("BABYLON_WORKER_IMAGE", image)) if not value]

        if missing:
            raise ApiConfigurationError(f"Missing configuration: {', '.join(missing)}")

        return cls(
            namespace=namespace,
            image=image,
            service_account=os.environ.get("BABYLON_WORKER_SERVICE_ACCOUNT") or "babylon-worker",
            secret_name=os.environ.get("BABYLON_WORKER_SECRET") or None,
            pull_secret=os.environ.get("BABYLON_WORKER_PULL_SECRET") or None,
            node_selector=_json_env("BABYLON_WORKER_NODE_SELECTOR", dict),
            tolerations=_json_env("BABYLON_WORKER_TOLERATIONS", list),
        )


def _json_env(name: str, kind: type[dict] | type[list]) -> dict | list | None:
    """JSON written by Helm (`toJson`): a dict of labels or a list of tolerations. Empty means not set."""
    raw = os.environ.get(name, "").strip()
    try:
        value = json.loads(raw) if raw else None
    except ValueError as exc:
        raise ApiConfigurationError(f"{name} is not valid JSON: {exc}") from exc
    if value is None:
        return None
    if not isinstance(value, kind) or (kind is list and not all(isinstance(item, dict) for item in value)):
        raise ApiConfigurationError(f"{name} must be a JSON {'object' if kind is dict else 'list of objects'}")
    return value or None


def current_namespace() -> str | None:
    """Namespace the Cosmo Tech Babylon API runs in = the tenant. None when it cannot be determined."""

    namespace = os.environ.get("BABYLON_API_NAMESPACE", "").strip()
    if namespace:
        return namespace
    try:
        return SA_NAMESPACE_FILE.read_text().strip() or None
    except OSError:
        return None


def new_operation_id() -> str:
    return uuid.uuid4().hex[:12]


def build_job(operation: str, request: BaseModel, operation_id: str, settings: JobSettings) -> client.V1Job:
    """The Job manifest (pure function: no API call, easy to test and to read)."""

    labels = {
        LABEL_MANAGED_BY: MANAGED_BY,
        LABEL_OPERATION_ID: operation_id,
        LABEL_OPERATION: operation,
        LABEL_CONTEXT: request.context,
        LABEL_TENANT: settings.namespace,
    }

    # Serialize the operation payload as JSON so it can be passed to the worker.
    # The worker runs in a separate container and needs a serialized payload to access the operation data
    payload = json.dumps({"operation": operation, "request": request.model_dump(mode="json")})

    env = [
        client.V1EnvVar(name="BABYLON_OPERATION", value=payload),
        client.V1EnvVar(name="BABYLON_K8S_AUTH", value="incluster"),
        client.V1EnvVar(name="HOME", value=WORK_DIR),  # git and Babylon write under /work
        # Tenant lock Lease in the API namespace, held by this operation.
        client.V1EnvVar(name="BABYLON_OPERATION_ID", value=operation_id),
        client.V1EnvVar(name="BABYLON_LOCK_NAMESPACE", value=settings.namespace),
        # Longer than the Job deadline: a killed worker frees the tenant at most 5 min after the deadline.
        client.V1EnvVar(name="BABYLON_LOCK_DURATION", value=str(settings.active_deadline_seconds + 300)),
    ]

    env_from = None
    if settings.secret_name:
        env_from = [client.V1EnvFromSource(secret_ref=client.V1SecretEnvSource(name=settings.secret_name))]

    container = client.V1Container(
        name="worker",
        image=settings.image,
        command=["python", "-m", "babylon_api.worker"],
        env=env,
        env_from=env_from,
        working_dir=WORK_DIR,
        termination_message_policy="File",  # the worker writes its JSON result in /dev/termination-log
        volume_mounts=[
            client.V1VolumeMount(name="work", mount_path=WORK_DIR),
            client.V1VolumeMount(name="tmp", mount_path="/tmp"),
        ],
        security_context=client.V1SecurityContext(
            allow_privilege_escalation=False,
            read_only_root_filesystem=True,  # only /work and /tmp are writable
            run_as_non_root=True,
            capabilities=client.V1Capabilities(drop=["ALL"]),
        ),
        resources=client.V1ResourceRequirements(
            requests={"cpu": "100m", "memory": "256Mi"},
            limits={"memory": "1Gi"},
        ),
    )

    pod = client.V1PodSpec(
        restart_policy="Never",
        service_account_name=settings.service_account,
        image_pull_secrets=[client.V1LocalObjectReference(name=settings.pull_secret)] if settings.pull_secret else None,
        node_selector=settings.node_selector,
        tolerations=settings.tolerations,  # Kubernetes JSON dicts, sent as-is
        containers=[container],
        volumes=[
            client.V1Volume(name="work", empty_dir=client.V1EmptyDirVolumeSource()),
            client.V1Volume(name="tmp", empty_dir=client.V1EmptyDirVolumeSource()),
        ],
        security_context=client.V1PodSecurityContext(
            run_as_non_root=True,
            seccomp_profile=client.V1SeccompProfile(type="RuntimeDefault"),
        ),
    )

    return client.V1Job(
        api_version="batch/v1",
        kind="Job",
        metadata=client.V1ObjectMeta(name=f"babylon-{operation}-{operation_id}", namespace=settings.namespace, labels=labels),
        spec=client.V1JobSpec(
            # No automatic retry: re-running a half-done destroy/apply must be a human decision.
            backoff_limit=0,
            active_deadline_seconds=settings.active_deadline_seconds,
            ttl_seconds_after_finished=settings.ttl_seconds_after_finished,
            template=client.V1PodTemplateSpec(metadata=client.V1ObjectMeta(labels=labels), spec=pod),
        ),
    )


def job_status(job: client.V1Job) -> str:
    """pending (pod not started) -> running -> succeeded | failed."""

    status = job.status or client.V1JobStatus()

    for condition in status.conditions or []:
        if condition.status == "True" and condition.type in ("Complete", "Failed"):
            return "succeeded" if condition.type == "Complete" else "failed"

    if status.succeeded:
        return "succeeded"
    if status.failed:
        return "failed"
    if status.active:
        return "running"
    return "pending"


def find_active_operation(batch_api: client.BatchV1Api, namespace: str, context: str) -> str | None:
    """Id of a pending/running operation on `context` in this namespace (= tenant), if any. Used by the API to answer 409 early."""

    selector = f"{LABEL_MANAGED_BY}={MANAGED_BY},{LABEL_CONTEXT}={context}"

    for job in batch_api.list_namespaced_job(namespace, label_selector=selector).items:
        if job_status(job) in ("pending", "running"):
            return (job.metadata.labels or {}).get(LABEL_OPERATION_ID)
    return None


def _worker_result(core_api: client.CoreV1Api, namespace: str, operation_id: str) -> dict | None:
    """The JSON summary written by the worker in its termination message, if any."""

    pods = core_api.list_namespaced_pod(namespace, label_selector=f"{LABEL_OPERATION_ID}={operation_id}").items
    for pod in pods:
        for container in (pod.status and pod.status.container_statuses) or []:
            terminated = container.state and container.state.terminated
            if terminated and terminated.message:
                try:
                    return json.loads(terminated.message)
                except ValueError:
                    return {"error": terminated.message}
    return None


def get_operation(batch_api: client.BatchV1Api, core_api: client.CoreV1Api, namespace: str, operation_id: str) -> dict | None:
    """Status of an operation, read from its Job. None if Operation not found or expired (already cleaned up by the TTL)."""

    jobs = batch_api.list_namespaced_job(namespace, label_selector=f"{LABEL_OPERATION_ID}={operation_id}").items

    if not jobs:
        return None

    job = jobs[0]
    labels = job.metadata.labels or {}
    status = job_status(job)
    result = _worker_result(core_api, namespace, operation_id) if status in ("succeeded", "failed") else None

    return {
        "operation_id": operation_id,
        "operation": labels.get(LABEL_OPERATION),
        "context": labels.get(LABEL_CONTEXT),
        "tenant": labels.get(LABEL_TENANT),
        "status": status,
        "job_name": job.metadata.name,
        "created_at": job.metadata.creation_timestamp,
        "result": result,
    }
