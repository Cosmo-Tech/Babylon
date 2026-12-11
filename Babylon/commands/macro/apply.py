from json import JSONDecodeError, dumps, loads
from logging import getLogger
from pathlib import Path as PathlibPath

from click import Path as ClickPath
from click import argument, command, echo, option, style
from kubernetes.client import ApiException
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


def update_webapp_organization_id(namespace: str, organization_id: str) -> None:
    """Set ORGANIZATION_ID in the Web App GlobalConfiguration.json deployed by Terraform."""
    config_key = "GlobalConfiguration.json"
    try:
        k8s_client = env.get_kubernetes_client()
        configmaps = k8s_client.list_namespaced_config_map(namespace=namespace).items
    except ApiException as e:
        logger.error(f"  [bold red]✘[/bold red] Could not list ConfigMaps in namespace {namespace}: {e.reason}")
        return

    webapp_configmaps = [cm for cm in configmaps if cm.metadata.name.endswith("-configmap-config") and config_key in (cm.data or {})]
    if not webapp_configmaps:
        logger.error("  [bold red]✘[/bold red] Web App ConfigMap not found. Please deploy the Web App before babylon apply.")
        return

    for configmap in webapp_configmaps:
        name = configmap.metadata.name
        try:
            config = loads(configmap.data[config_key])
        except JSONDecodeError as e:
            logger.error(f"  [bold red]✘[/bold red] Invalid {config_key} in ConfigMap {name}: {e}")
            continue

        config["ORGANIZATION_ID"] = organization_id
        body = {"data": {config_key: dumps(config, indent=4)}}
        try:
            k8s_client.patch_namespaced_config_map(name=name, namespace=namespace, body=body)
        except ApiException as e:
            logger.error(f"  [bold red]✘[/bold red] Could not update ConfigMap {name}: {e.reason}")
            continue
        logger.info(f"  [green]✔[/green] Web App ConfigMap [cyan]{name}[/cyan] updated")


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
