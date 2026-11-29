"""devxkit command-line entry point."""

from typing import Annotated

import typer

from . import __version__
from .agent.cli import app as agent_app
from .catalog.cli import app as catalog_app
from .ci.cli import app as ci_app
from .context.cli import app as context_app
from .dashboard.cli import app as dashboard_app
from .db.cli import app as db_app
from .delivery.cli import app as delivery_app
from .dotfiles.cli import app as dotfiles_app
from .ecosystem.cli import app as ecosystem_app
from .events.cli import app as event_app
from .gitnexus.cli import app as gitnexus_app
from .herdr.cli import app as herdr_app
from .knowledge.cli import app as knowledge_app
from .playwright.cli import app as playwright_app
from .profile import app as profile_app
from .project import app as project_app
from .release.cli import app as release_app
from .routing.cli import app as route_app
from .serena import app as serena_app
from .skills.cli import app as skills_app
from .tasks.cli import app as tasks_app
from .tools.cli import app as tools_app
from .workers.cli import app as workers_app

app = typer.Typer(help="Governed project operations CLI.", no_args_is_help=True)
app.add_typer(agent_app, name="agent")
app.add_typer(catalog_app, name="catalog")
app.add_typer(ci_app, name="ci")
app.add_typer(context_app, name="context")
app.add_typer(dashboard_app, name="dashboard")
app.add_typer(db_app, name="db")
app.add_typer(delivery_app, name="delivery")
app.add_typer(dotfiles_app, name="dotfiles")
app.add_typer(ecosystem_app, name="ecosystem")
app.add_typer(event_app, name="event")
app.add_typer(gitnexus_app, name="gitnexus")
app.add_typer(herdr_app, name="herdr")
app.add_typer(knowledge_app, name="knowledge")
app.add_typer(playwright_app, name="playwright")
app.add_typer(profile_app, name="profile")
app.add_typer(project_app, name="project")
app.add_typer(release_app, name="release")
app.add_typer(route_app, name="route")
app.add_typer(serena_app, name="serena")
app.add_typer(skills_app, name="skills")
app.add_typer(tasks_app, name="task")
app.add_typer(tools_app, name="tools")
app.add_typer(workers_app, name="workers")


def _version_callback(value: bool) -> None:
    if value:
        typer.echo(f"devxkit {__version__}")
        raise typer.Exit


@app.callback()
def main(
    version: Annotated[
        bool,
        typer.Option("--version", callback=_version_callback, is_eager=True, help="Show version."),
    ] = False,
) -> None:
    """Run devxkit."""


if __name__ == "__main__":
    app()
