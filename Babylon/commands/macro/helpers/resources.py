"""The real Babylon deployers and deleters, given to Babylon.core by the CLI (and the API worker)."""

from functools import cache

from Babylon.commands.api.organization import get_organization_api_instance
from Babylon.commands.api.solution import get_solution_api_instance
from Babylon.commands.macro.build import build
from Babylon.commands.macro.deploy_organization import deploy_organization
from Babylon.commands.macro.deploy_solution import deploy_solution
from Babylon.commands.macro.deploy_webapp import deploy_webapp
from Babylon.commands.macro.deploy_workspace import deploy_workspace
from Babylon.commands.macro.helpers.webapp import destroy_webapp
from Babylon.commands.macro.helpers.workspace import delete_api_resource
from Babylon.commands.macro.helpers.workspace.destroy_helper import destroy_workspace
from Babylon.core.operations import Deleter, Deployer
from Babylon.utils.credentials import get_keycloak_token


def default_deployers() -> dict[str, Deployer]:
    return {
        "build": lambda manifest, deploy_dir: build(namespace=manifest.namespace, file_content=manifest.content),
        "organization": lambda manifest, deploy_dir: deploy_organization(namespace=manifest.namespace, file_content=manifest.content),
        "solution": lambda manifest, deploy_dir: deploy_solution(namespace=manifest.namespace, file_content=manifest.content),
        "webapp": lambda manifest, deploy_dir: deploy_webapp(namespace=manifest.namespace, file_content=manifest.content),
        "workspace": lambda manifest, deploy_dir: deploy_workspace(
            namespace=manifest.namespace, file_content=manifest.content, deploy_dir=deploy_dir
        ),
    }


def default_deleters() -> dict[str, Deleter]:
    """Keycloak credentials are fetched once per destroy, on first use."""
    credentials = cache(get_keycloak_token)

    def org_id(state: dict) -> str:
        return state["services"]["api"]["organization_id"]

    def delete_solution(state: dict) -> None:
        token, config = credentials()
        api = get_solution_api_instance(config=config, keycloak_token=token)
        sol_id = state["services"]["api"]["solution_id"]
        delete_api_resource(api.delete_solution, "Solution", org_id(state), sol_id, state, "solution_id")

    def delete_workspace(state: dict) -> None:
        token, config = credentials()
        destroy_workspace(state, config, token, org_id(state))

    def delete_organization(state: dict) -> None:
        token, config = credentials()
        api = get_organization_api_instance(config=config, keycloak_token=token)
        delete_api_resource(api.delete_organization, "Organization", None, org_id(state), state, "organization_id")

    return {
        "solution": delete_solution,
        "workspace": delete_workspace,
        "organization": delete_organization,
        "webapp": destroy_webapp,
    }
