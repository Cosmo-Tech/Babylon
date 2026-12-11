from datetime import datetime, timezone
from json import JSONDecodeError, dumps, loads
from logging import getLogger
from pathlib import Path as PathlibPath

from click import Path as ClickPath
from click import argument, command, echo, option, style
from kubernetes.client import ApiException, AppsV1Api
from yaml import safe_dump, safe_load

from Babylon.commands.macro.build import build
from Babylon.commands.macro.deploy_organization import deploy_organization
from Babylon.commands.macro.deploy_solution import deploy_solution
from Babylon.commands.macro.deploy_workspace import deploy_workspace
from Babylon.commands.macro.helpers.common import resolve_inclusion_exclusion
from Babylon.utils.decorators import injectcontext
from Babylon.utils.environment import Environment

logger = getLogger(__name__)
env = Environment()

WEBAPP_CONFIGMAP_NAME = "cosmotech-business-webapp-server-configmap-config"
WEBAPP_CONFIG_KEY = "GlobalConfiguration.json"
WEBAPP_DEPLOYMENT_NAME = "cosmotech-business-webapp-server"


def load_resources_from_files(files_to_deploy: list[PathlibPath]) -> tuple[list, list, list, list]:
    resources = []
    for f in files_to_deploy:
        resource = {}
        with open(f) as input_file:
            content = input_file.read()
            escaped_content = content.replace("{{", "${").replace("}}", "}")
            yaml_data = safe_load(escaped_content)
            resource["kind"] = yaml_data.get("kind")
            resource["namespace"] = safe_dump(yaml_data.get("namespace"))
            resource["content"] = escaped_content
            resource["file_path"] = f
            resources.append(resource)
    builds = list(filter(lambda x: x.get("kind") == "Build", resources))
    organizations = list(filter(lambda x: x.get("kind") == "Organization", resources))
    solutions = list(filter(lambda x: x.get("kind") == "Solution", resources))
    workspaces = list(filter(lambda x: x.get("kind") == "Workspace", resources))
    return (builds, organizations, solutions, workspaces)


def deploy_objects(objects: list, object_type: str, deploy_dir: PathlibPath):
    for o in objects:
        content = o.get("content")
        namespace = o.get("namespace")
        if object_type == "build":
            build(namespace=namespace, file_content=content)
        elif object_type == "organization":
            deploy_organization(namespace=namespace, file_content=content)
        elif object_type == "solution":
            deploy_solution(namespace=namespace, file_content=content)
        elif object_type == "workspace":
            deploy_workspace(namespace=namespace, file_content=content, deploy_dir=deploy_dir)


def _read_webapp_config(k8s_client, namespace: str) -> dict | None:
    """Return the parsed Web App GlobalConfiguration.json, or None if it cannot be read."""
    try:
        configmap = k8s_client.read_namespaced_config_map(name=WEBAPP_CONFIGMAP_NAME, namespace=namespace)
        raw_config = (configmap.data or {}).get(WEBAPP_CONFIG_KEY)
        if raw_config is None:
            logger.error(f"  [bold red]✘[/bold red] {WEBAPP_CONFIG_KEY} not found in Web App ConfigMap")
            return None
        return loads(raw_config)
    except ApiException as e:
        if e.status == 404:
            logger.error("  [bold red]✘[/bold red] Web App ConfigMap not found. Please deploy the Web App before babylon apply.")
        else:
            logger.error(f"  [bold red]✘[/bold red] Could not read Web App ConfigMap: {e.reason}")
    except JSONDecodeError as e:
        logger.error(f"  [bold red]✘[/bold red] Invalid {WEBAPP_CONFIG_KEY} in Web App ConfigMap: {e}")
    return None


def _restart_webapp(k8s_client, namespace: str) -> bool:
    """Restart the Web App pods like kubectl rollout restart, so they reload the ConfigMap."""
    restarted_at = datetime.now(timezone.utc).isoformat()
    body = {"spec": {"template": {"metadata": {"annotations": {"kubectl.kubernetes.io/restartedAt": restarted_at}}}}}
    try:
        AppsV1Api(k8s_client.api_client).patch_namespaced_deployment(name=WEBAPP_DEPLOYMENT_NAME, namespace=namespace, body=body)
        return True
    except ApiException as e:
        logger.error(
            f"  [bold red]✘[/bold red] Web App config updated, but restart failed: {e.reason}. "
            f"Run: kubectl rollout restart deployment/{WEBAPP_DEPLOYMENT_NAME} -n {namespace}"
        )
        return False


def update_webapp_organization_id(namespace: str, organization_id: str) -> None:
    """Set ORGANIZATION_ID in the Web App config deployed by Terraform, then restart the Web App to load it."""
    k8s_client = env.get_kubernetes_client()
    config = _read_webapp_config(k8s_client, namespace)
    if config is None:
        return
    if config.get("ORGANIZATION_ID") == organization_id:
        logger.info(f"  [green]✔[/green] Web App already uses organization [cyan]{organization_id}[/cyan]")
        return

    config["ORGANIZATION_ID"] = organization_id
    try:
        k8s_client.patch_namespaced_config_map(
            name=WEBAPP_CONFIGMAP_NAME, namespace=namespace, body={"data": {WEBAPP_CONFIG_KEY: dumps(config, indent=4)}}
        )
    except ApiException as e:
        logger.error(f"  [bold red]✘[/bold red] Could not update Web App ConfigMap: {e.reason}")
        return
    if _restart_webapp(k8s_client, namespace):
        logger.info(f"  [green]✔[/green] Web App updated with organization [cyan]{organization_id}[/cyan] and restarted")


def print_section(data: dict, highlight_urls: bool = False):
    for key, value in data.items():
        if not value:
            continue
        label = f"  • {key.replace('_', ' ').title()}"
        styled_label = style(f"{label:<20}:", fg="cyan", bold=True)

        if highlight_urls and "url" in key.lower():
            styled_value = style(str(value).strip(), fg="bright_blue", underline=True)
        else:
            styled_value = style(str(value).strip(), fg="white")

        echo(f"{styled_label} {styled_value}")


@command()
@injectcontext()
@argument("deploy_dir", type=ClickPath(dir_okay=True, exists=True, path_type=PathlibPath))
@option(
    "--var-file",
    "variables_files",
    type=ClickPath(file_okay=True, exists=True, path_type=PathlibPath),
    default=["./variables.yaml"],
    multiple=True,
    help="Specify the path of your variable file. By default, it takes the variables.yaml file.",
)
@option("--include", "include", multiple=True, type=str, help="Specify the resources to deploy.")
@option("--exclude", "exclude", multiple=True, type=str, help="Specify the resources to exclude from deployment.")
def apply(
    deploy_dir: PathlibPath,
    include: tuple[str, ...],
    exclude: tuple[str, ...],
    variables_files: tuple[PathlibPath, ...],
):
    """Macro Apply"""
    build, organization, solution, workspace = resolve_inclusion_exclusion(include, exclude)
    files_to_deploy = list(filter(lambda x: x.suffix in [".yaml", ".yml"], deploy_dir.iterdir()))
    env.set_variable_files(list(variables_files))
    builds, organizations, solutions, workspaces = load_resources_from_files(files_to_deploy)
    if build:
        deploy_objects(builds, "build", deploy_dir)
    if organization:
        deploy_objects(organizations, "organization", deploy_dir)
    if solution:
        deploy_objects(solutions, "solution", deploy_dir)
    if workspace:
        deploy_objects(workspaces, "workspace", deploy_dir)
    final_state = env.get_state_from_local()
    services = final_state.get("services", {})
    api_data = services.get("api", {})
    organization_id = api_data.get("organization_id")
    if organization_id:
        update_webapp_organization_id(env.environ_id, organization_id)
    echo(style("\n📋 Deployment Summary", bold=True, fg="yellow"))
    print_section(api_data)
    echo(style("\n✨ Deployment process complete", fg="white", bold=True))
