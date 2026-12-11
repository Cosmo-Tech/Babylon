from logging import getLogger
from pathlib import Path
from shutil import copy

from click import Choice, argument, command, echo, option, style

from Babylon.utils.environment import Environment

logger = getLogger(__name__)
env = Environment()

# Constants

_VARIABLES_TEMPLATE = "variables.yaml"

_WORKSPACE_TEMPLATES = {
    "powerbi": "Workspace_powerbi.yaml",
    "superset": "Workspace_superset.yaml",
}
_PROJECT_YAML_FILES = [
    "Build.yaml",
    "Organization.yaml",
    "Solution.yaml",
]

# Dashboard sub-directories to scaffold under <project>/dashboard/
_SUPPORTED_BI_PROVIDERS = {"powerbi", "superset"}
_SUPPORTED_CLOUD_PROVIDERS = {"azure", "kob"}

# Private helpers


def _get_provider_template(cloud_provider: str, filename: str) -> Path:
    """Return the template path for *filename* scoped to *cloud_provider* when available,
    falling back to the shared yaml directory otherwise."""
    provider = cloud_provider.lower()
    if provider in _SUPPORTED_CLOUD_PROVIDERS:
        return env.original_template_path / "yaml" / provider / filename
    return env.original_template_path / "yaml" / filename


def _ensure_variables_file(variables_path: Path, variables_file: str, cloud_provider: str) -> None:
    """Log success when *variables_path* exists, otherwise copy the template."""
    if variables_path.exists():
        logger.info(f"  [green]✔[/green] Variables file [cyan]{variables_file}[/cyan] already exists.")
        return

    logger.warning("  [bold yellow]![/bold yellow] Variables file not found")
    logger.info("  [dim]→ Generating variables file from template...[/dim]")
    try:
        variables_template = _get_provider_template(cloud_provider, _VARIABLES_TEMPLATE)
        copy(variables_template, variables_path)
        if variables_path.exists():
            logger.info(f"  [green]✔[/green] Generated [cyan]{variables_file}[/cyan]")
        else:
            logger.error(f"  [bold red]✘[/bold red] Failed to generate [cyan]{variables_file}[/cyan]")
    except OSError as exc:
        logger.exception(f"  [bold red]✘[/bold red] Failed to generate variables file: {exc}")


def _scaffold_project(
    project_path: Path,
    variables_path: Path,
    variables_file: str,
    cloud_provider: str,
    bi_provider: str,
) -> None:
    """Create the full project directory structure and copy all template files."""
    try:
        _create_project_dir(project_path)
        _copy_yaml_templates(project_path, bi_provider)
        _create_postgres_jobs(project_path)
        _create_postgres_scripts(project_path)
        _create_dashboard_dirs(project_path, bi_provider)
        _copy_variables_template(variables_path, variables_file, cloud_provider)
        _print_success_summary(project_path, variables_file)
    except OSError as exc:
        logger.error("  [bold red]✘[/bold red] An error occurred while scaffolding see babylon logs for details")
        logger.debug(f"  [bold red]✘[/bold red] Error details: {exc}", exc_info=True)


def _create_project_dir(project_path: Path) -> None:
    project_path.mkdir(parents=True, exist_ok=True)
    if project_path.exists():
        logger.info(f"  [dim]→ Created directory: {project_path}[/dim]")
    else:
        logger.error(f"  [bold red]✘[/bold red] Failed to create directory: {project_path}")


def _copy_yaml_templates(project_path: Path, bi_provider: str) -> None:
    """Copy the YAML templates into the project directory, including the BI-provider workspace file."""
    for filename in _PROJECT_YAML_FILES:
        src = env.original_template_path / "yaml" / filename
        if src.exists():
            copy(src, project_path / filename)
            logger.info(f"  [green]✔[/green] Generated [white]{filename}[/white]")

    workspace_filename = _WORKSPACE_TEMPLATES.get(bi_provider.lower())
    if workspace_filename:
        src = env.original_template_path / "yaml" / workspace_filename
        if src.exists():
            # Renames to Workspace.yaml or retains original Workspace_<provider>.yaml
            dest_filename = f"Workspace_{bi_provider.lower()}.yaml"
            copy(src, project_path / dest_filename)
            logger.info(f"  [green]✔[/green] Generated [white]{dest_filename}[/white]")


def _create_postgres_jobs(project_path: Path) -> None:
    postgres_jobs_path = project_path / "postgres" / "jobs"
    postgres_jobs_path.mkdir(parents=True, exist_ok=True)
    if postgres_jobs_path.exists():
        logger.info("  [dim]→ Created directory: postgres/jobs[/dim]")
    else:
        logger.error("  [bold red]✘[/bold red] Failed to create directory: postgres/jobs")

    k8s_template = env.original_template_path / "yaml" / "k8s_job.yaml"
    if k8s_template.exists():
        copy(k8s_template, postgres_jobs_path / "k8s_job.yaml")
        logger.info("  [green]✔[/green] Generated [white]postgres/jobs/k8s_job.yaml[/white]")


def _create_postgres_scripts(project_path: Path) -> None:
    """Create the postgres/scripts/ directory and copy the sample SQL script templates."""
    postgres_scripts_path = project_path / "postgres" / "scripts"
    postgres_scripts_path.mkdir(parents=True, exist_ok=True)
    if postgres_scripts_path.exists():
        logger.info("  [dim]→ Created directory: postgres/scripts[/dim]")
    else:
        logger.error("  [bold red]✘[/bold red] Failed to create directory: postgres/scripts")

    scripts_template_dir = env.original_template_path / "postgres" / "scripts"
    if not scripts_template_dir.exists():
        return
    for sql_template in sorted(scripts_template_dir.glob("*.sql")):
        copy(sql_template, postgres_scripts_path / sql_template.name)
        logger.info(f"  [green]✔[/green] Generated [white]postgres/scripts/{sql_template.name}[/white]")


def _create_dashboard_dirs(project_path: Path, bi_provider: str) -> None:
    """Create the dashboard/<provider>/ sub-directory for the detected/selected *bi_provider*."""
    provider = bi_provider.lower() if bi_provider and bi_provider.lower() in _SUPPORTED_BI_PROVIDERS else "superset"
    provider_path = project_path / "dashboard" / provider
    provider_path.mkdir(parents=True, exist_ok=True)
    if provider_path.exists():
        logger.info(f"  [dim]→ Created directory: dashboard/{provider}[/dim]")
    else:
        logger.error(f"  [bold red]✘[/bold red] Failed to create directory: dashboard/{provider}")


def _copy_variables_template(variables_path: Path, variables_file: str, cloud_provider: str) -> None:
    variables_template = _get_provider_template(cloud_provider, _VARIABLES_TEMPLATE)
    copy(variables_template, variables_path)
    if variables_path.exists():
        logger.info(f"  [green]✔[/green] Generated [white]{variables_file}[/white] (provider: {cloud_provider})")
    else:
        logger.error(f"  [bold red]✘[/bold red] Failed to generate [white]{variables_file}[/white]")


def _print_success_summary(project_path: Path, variables_file: str) -> None:
    echo(style("\n🚀 Project successfully initialized!", fg="green", bold=True))
    echo(style(f"   Path: {project_path}", fg="white", dim=True))
    echo(style("\nNext steps:", fg="white", bold=True))
    echo(style(f"  1. Edit your variables in {variables_file}", fg="cyan"))
    echo(style("  2. Run your first deployment command", fg="cyan"))


@command()
@option("--project-folder", default="project", help="Name of the project folder to create (default: 'project').")
@option("--variables-file", default="variables.yaml", help="Name of the variables file (default: 'variables.yaml').")
@argument("cloud_provider", type=Choice(["azure", "kob"], case_sensitive=False))
@argument("bi_provider", type=Choice(["powerbi", "superset"], case_sensitive=False))
def init(project_folder: str, variables_file: str, cloud_provider: str, bi_provider: str):
    """
    Scaffolds a new Babylon project structure using YAML templates.

    arguments:

      cloud_provider: Target cloud provider used to select the variables template (e.g. 'azure', 'kob').
      bi_provider:    Target BI/Dashboard provider ('powerbi', 'superset'). Default: 'superset'.
    """
    cwd = Path.cwd()
    project_path = cwd / project_folder
    variables_path = cwd / variables_file

    # Validation mode: project folder already exists — check each component.
    if project_path.exists():
        logger.info(f"  [green]✔[/green] Project directory [cyan]{project_folder}[/cyan] already exists.")
        _ensure_variables_file(variables_path, variables_file, cloud_provider)
        return None

    # Scaffold mode: nothing exists yet — build everything from scratch.
    _scaffold_project(project_path, variables_path, variables_file, cloud_provider, bi_provider)
