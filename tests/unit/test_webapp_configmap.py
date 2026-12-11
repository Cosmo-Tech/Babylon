import json
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from kubernetes.client import ApiException

from Babylon.commands.macro.apply import (
    WEBAPP_CONFIGMAP_NAME,
    WEBAPP_DEPLOYMENT_NAME,
    update_webapp_organization_id,
)


def _configmap(data):
    return SimpleNamespace(metadata=SimpleNamespace(name=WEBAPP_CONFIGMAP_NAME), data=data)


def _run(read_result):
    k8s_client = MagicMock()
    if isinstance(read_result, Exception):
        k8s_client.read_namespaced_config_map.side_effect = read_result
    else:
        k8s_client.read_namespaced_config_map.return_value = read_result
    with patch("Babylon.commands.macro.apply.env") as env, patch("Babylon.commands.macro.apply.AppsV1Api") as apps_api_class:
        env.get_kubernetes_client.return_value = k8s_client
        update_webapp_organization_id("tenant-ns", "o-new")
    return k8s_client, apps_api_class.return_value


def test_updates_only_organization_id_and_restarts_webapp():
    config = {"ORGANIZATION_ID": "o-old", "PUBLIC_URL": "/tenant-dev/webapp", "WORKSPACES_IDS_FILTER": None}
    k8s_client, apps_api = _run(_configmap({"GlobalConfiguration.json": json.dumps(config)}))

    k8s_client.read_namespaced_config_map.assert_called_once_with(name=WEBAPP_CONFIGMAP_NAME, namespace="tenant-ns")
    kwargs = k8s_client.patch_namespaced_config_map.call_args.kwargs
    assert kwargs["name"] == WEBAPP_CONFIGMAP_NAME
    assert kwargs["namespace"] == "tenant-ns"
    updated = json.loads(kwargs["body"]["data"]["GlobalConfiguration.json"])
    assert updated == {**config, "ORGANIZATION_ID": "o-new"}

    restart = apps_api.patch_namespaced_deployment.call_args.kwargs
    assert restart["name"] == WEBAPP_DEPLOYMENT_NAME
    assert restart["namespace"] == "tenant-ns"
    assert "kubectl.kubernetes.io/restartedAt" in restart["body"]["spec"]["template"]["metadata"]["annotations"]


def test_missing_configmap_logs_error(caplog):
    k8s_client, apps_api = _run(ApiException(status=404, reason="Not Found"))

    k8s_client.patch_namespaced_config_map.assert_not_called()
    apps_api.patch_namespaced_deployment.assert_not_called()
    assert "Please deploy the Web App before babylon apply" in caplog.text


def test_unchanged_organization_id_does_not_restart():
    k8s_client, apps_api = _run(_configmap({"GlobalConfiguration.json": json.dumps({"ORGANIZATION_ID": "o-new"})}))

    k8s_client.patch_namespaced_config_map.assert_not_called()
    apps_api.patch_namespaced_deployment.assert_not_called()


def test_invalid_json_is_not_patched(caplog):
    k8s_client, apps_api = _run(_configmap({"GlobalConfiguration.json": "{not json"}))

    k8s_client.patch_namespaced_config_map.assert_not_called()
    apps_api.patch_namespaced_deployment.assert_not_called()
    assert "Invalid GlobalConfiguration.json" in caplog.text
