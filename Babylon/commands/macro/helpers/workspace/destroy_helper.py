from logging import getLogger

from Babylon.commands.api.workspace import get_workspace_api_instance
from Babylon.commands.macro.helpers.workspace.api_cosmotech_helper import delete_api_resource
from Babylon.commands.macro.helpers.workspace.kubernetes_helper import delete_kubernetes_resources, destroy_postgres_schema
from Babylon.commands.macro.helpers.workspace.superset_helper import destroy_dashboard_assets
from Babylon.utils.environment import Environment

logger = getLogger(__name__)
env = Environment()


def destroy_workspace(state: dict, config: dict, keycloak_token: str, org_id: str) -> None:
    """Delete all workspace-level resources: Postgres schema, Kubernetes resources,
    dataviz provider assets (Superset or Power BI), and the Workspace API object."""
    api_state = state["services"]["api"]
    schema_state = state["services"]["postgres"]

    # The provider is persisted at deploy time so the correct host/identities
    # (in-cluster for Superset, external Azure PostgreSQL for Power BI) are
    # used for teardown.
    provider = (schema_state.get("provider") or "powerbi").strip().lower()

    destroy_postgres_schema(schema_state["schema_name"], state, provider=provider)
    state["services"]["postgres"]["provider"] = ""
    delete_kubernetes_resources(
        namespace=env.environ_id,
        organization_id=org_id,
        workspace_id=api_state["workspace_id"],
    )

    if not destroy_dashboard_assets(provider, state, config):
        logger.warning(f"  [yellow]⚠[/yellow] Dataviz ('{provider}') asset cleanup was not fully successful")

    api = get_workspace_api_instance(config=config, keycloak_token=keycloak_token)
    delete_api_resource(api.delete_workspace, "Workspace", org_id, api_state["workspace_id"], state, "workspace_id")
