"""Typer + Rich CLI entry point for berat2pdf."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import typer
from rich.console import Console
from rich.progress import (
    BarColumn,
    MofNCompleteColumn,
    Progress,
    SpinnerColumn,
    TextColumn,
    TimeElapsedColumn,
)
from rich.table import Table

from berat2pdf.converter import ConversionItemResult, ConversionSummary, convert_batch

app = typer.Typer(
    add_completion=False,
    help="GİB e-Defter Berat XML/ZIP dosyalarını lxml + Playwright ile PDF'e dönüştürür.",
)


def _render_summary(console: Console, summary: ConversionSummary, out_dir: Path) -> None:
    table = Table(title="e-Defter Berat PDF Özeti", show_header=True, header_style="bold cyan")
    table.add_column("Toplam", justify="right", style="bold")
    table.add_column("Başarılı", justify="right", style="green")
    table.add_column(
        "Atlanan (Defter/DR)", justify="right", style="yellow" if summary.skipped else "dim"
    )
    table.add_column("Hatalı", justify="right", style="red" if summary.failed else "dim")
    table.add_column("Çıktı Klasörü", style="blue")
    table.add_row(
        str(summary.total),
        str(summary.succeeded),
        str(summary.skipped),
        str(summary.failed),
        str(out_dir),
    )
    console.print()
    console.print(table)


@app.command()
def main(
    input_path: Annotated[
        Path | None,
        typer.Argument(help="XML/ZIP dosyası veya klasör yolu (varsayılan: mevcut dizin)."),
    ] = None,
    xsl: Annotated[
        Path | None,
        typer.Option(
            "--xsl",
            "-x",
            help="İsteğe bağlı XSLT şablonu (yoksa dahili Python şablonu kullanılır).",
        ),
    ] = None,
    output: Annotated[
        Path,
        typer.Option("--output", "-o", help="PDF çıktı klasörü."),
    ] = Path("pdfs"),
    recursive: Annotated[
        bool,
        typer.Option("--recursive", "-r", help="Alt klasörleri de tara."),
    ] = False,
    landscape: Annotated[
        bool,
        typer.Option("--landscape", "-l", help="Sayfaları yatay (landscape) üret."),
    ] = False,
) -> None:
    """XML ve (iç içe) ZIP içindeki e-Defter Berat belgelerini PDF'e dönüştürür."""
    console = Console()
    target = input_path if input_path is not None else Path.cwd()

    try:
        with Progress(
            SpinnerColumn(),
            TextColumn("[progress.description]{task.description}"),
            BarColumn(),
            MofNCompleteColumn(),
            TimeElapsedColumn(),
            console=console,
            transient=False,
        ) as progress:
            task_id = progress.add_task("Dönüştürülüyor...", total=None)

            def on_done(idx: int, total: int, item: ConversionItemResult) -> None:
                progress.update(task_id, total=total, completed=idx)
                if item.skipped:
                    progress.console.print(
                        f"[yellow]ATLANDI[/yellow] ({item.duration_sec:.2f}s) "
                        f"{item.source_name} (berat değil)"
                    )
                elif item.success and item.output_path is not None:
                    progress.console.print(
                        f"[green]OK[/green]      ({item.duration_sec:.2f}s) "
                        f"{item.source_name} -> [cyan]{item.output_path.name}[/cyan]"
                    )
                else:
                    progress.console.print(
                        f"[red]HATA[/red]    ({item.duration_sec:.2f}s) "
                        f"{item.source_name} -> [red]{item.error}[/red]"
                    )

            summary = convert_batch(
                target,
                output,
                xsl_path=xsl,
                recursive=recursive,
                landscape=landscape,
                on_item_done=on_done,
            )
    except FileNotFoundError as exc:
        console.print(f"[red]HATA:[/red] {exc}")
        raise typer.Exit(code=1) from exc

    if summary.total == 0:
        console.print(
            f"[yellow]UYARI:[/yellow] İşlenecek .xml veya .zip dosyası bulunamadı ({target})."
        )
        return

    failed_discovery = [r for r in summary.results if not r.success and r.output_path is None]
    if failed_discovery and summary.succeeded == 0:
        for err_item in failed_discovery:
            console.print(f"[red]HATA[/red] {err_item.source_name} -> [red]{err_item.error}[/red]")

    _render_summary(console, summary, output.expanduser().resolve())

    if summary.failed > 0:
        raise typer.Exit(code=1)
