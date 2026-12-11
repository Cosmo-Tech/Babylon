import json
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from Babylon.commands.macro.apply import update_webapp_organization_id


def _configmap(name, data):
    return SimpleNamespace(metadata=SimpleNamespace(name=name), data=data)


def _run(configmaps):
    k8s_client = MagicMock()
    k8s_client.list_namespaced_config_map.return_value.items = configmaps
    with patch("Babylon.commands.macro.apply.env") as env:
        env.get_kubernetes_client.return_value = k8s_client
        update_webapp_organization_id("tenant-ns", "o-new")
    return k8s_client


def test_updates_only_organization_id():
    config = {"ORGANIZATION_ID": "o-old", "PUBLIC_URL": "/tenant-dev/webapp", "WORKSPACES_IDS_FILTER": None}
    k8s_client = _run(
        [
            _configmap("other-config", {"a": "b"}),
            _configmap("webapp-dev-configmap-config", {"GlobalConfiguration.json": json.dumps(config)}),
        ]
    )

    k8s_client.list_namespaced_config_map.assert_called_once_with(namespace="tenant-ns")
    kwargs = k8s_client.patch_namespaced_config_map.call_args.kwargs
    assert kwargs["name"] == "webapp-dev-configmap-config"
    assert kwargs["namespace"] == "tenant-ns"
    updated = json.loads(kwargs["body"]["data"]["GlobalConfiguration.json"])
    assert updated == {**config, "ORGANIZATION_ID": "o-new"}


def test_missing_configmap_logs_error(caplog):
    k8s_client = _run([_configmap("other-config", {"a": "b"})])

    k8s_client.patch_namespaced_config_map.assert_not_called()
    assert "Please deploy the Web App before babylon apply" in caplog.text


def test_invalid_json_is_not_patched(caplog):
    k8s_client = _run([_configmap("webapp-configmap-config", {"GlobalConfiguration.json": "{not json"})])

    k8s_client.patch_namespaced_config_map.assert_not_called()
    assert "Invalid GlobalConfiguration.json" in caplog.text
