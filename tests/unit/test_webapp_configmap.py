import json
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from kubernetes.client import ApiException

from Babylon.commands.macro.apply import WEBAPP_CONFIGMAP_NAME, update_webapp_organization_id


def _configmap(data):
    return SimpleNamespace(metadata=SimpleNamespace(name=WEBAPP_CONFIGMAP_NAME), data=data)


def _run(read_result):
    k8s_client = MagicMock()
    if isinstance(read_result, Exception):
        k8s_client.read_namespaced_config_map.side_effect = read_result
    else:
        k8s_client.read_namespaced_config_map.return_value = read_result
    with patch("Babylon.commands.macro.apply.env") as env:
        env.get_kubernetes_client.return_value = k8s_client
        update_webapp_organization_id("tenant-ns", "o-new")
    return k8s_client


def test_updates_only_organization_id():
    config = {"ORGANIZATION_ID": "o-old", "PUBLIC_URL": "/tenant-dev/webapp", "WORKSPACES_IDS_FILTER": None}
    k8s_client = _run(_configmap({"GlobalConfiguration.json": json.dumps(config)}))

    k8s_client.read_namespaced_config_map.assert_called_once_with(name=WEBAPP_CONFIGMAP_NAME, namespace="tenant-ns")
    kwargs = k8s_client.patch_namespaced_config_map.call_args.kwargs
    assert kwargs["name"] == WEBAPP_CONFIGMAP_NAME
    assert kwargs["namespace"] == "tenant-ns"
    updated = json.loads(kwargs["body"]["data"]["GlobalConfiguration.json"])
    assert updated == {**config, "ORGANIZATION_ID": "o-new"}


def test_missing_configmap_logs_error(caplog):
    k8s_client = _run(ApiException(status=404, reason="Not Found"))

    k8s_client.patch_namespaced_config_map.assert_not_called()
    assert "Please deploy the Web App before babylon apply" in caplog.text


def test_invalid_json_is_not_patched(caplog):
    k8s_client = _run(_configmap({"GlobalConfiguration.json": "{not json"}))

    k8s_client.patch_namespaced_config_map.assert_not_called()
    assert "Invalid GlobalConfiguration.json" in caplog.text
