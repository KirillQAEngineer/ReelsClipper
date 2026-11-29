"""Командная строка ``reelsclipper`` (contracts/cli.md). Команды добавляются по историям."""

from __future__ import annotations

import typer

from reelsclipper import __version__

app = typer.Typer(
    name="reelsclipper",
    help="Нарезка Reels 9:16 из длинного ролика по ссылке, локально на ПК.",
    no_args_is_help=True,
    add_completion=False,
)


def _version(value: bool) -> None:
    if value:
        typer.echo(__version__)
        raise typer.Exit()


@app.callback()
def main(
    version: bool = typer.Option(
        False, "--version", callback=_version, is_eager=True, help="Показать версию."
    ),
) -> None:
    """Нарезка Reels 9:16 из длинного ролика по ссылке, локально на ПК."""
