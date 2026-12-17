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
    help="GİB e-Defter Berat XML/ZIP dosyalarından PDF ve Excel raporu üretir (lxml + Playwright).",
)


def _render_summary(
    console: Console,
    summary: ConversionSummary,
    out_dir: Path,
    *,
    no_pdf: bool,
) -> None:
    table = Table(title="e-Defter Berat İşlem Özeti", show_header=True, header_style="bold cyan")
    table.add_column("İşlenen", justify="right", style="bold")
    table.add_column("Başarılı", justify="right", style="green")
    table.add_column(
        "Elenen (Onaysız)",
        justify="right",
        style="yellow" if summary.unsigned_skipped else "dim",
    )
    table.add_column("Hatalı", justify="right", style="red" if summary.failed else "dim")
    table.add_column("Çıktı", style="blue")
    out_label = (
        str(summary.excel_path)
        if no_pdf and summary.excel_path is not None
        else (
            f"{out_dir} (+ {summary.excel_path.name})"
            if summary.excel_path is not None
            else str(out_dir)
        )
    )
    table.add_row(
        str(summary.processed),
        str(summary.succeeded),
        str(summary.unsigned_skipped),
        str(summary.failed),
        out_label,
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
            help="XSLT şablonu (yoksa ZIP içi berat.xslt veya ./berat.xslt otomatik aranır).",
        ),
    ] = None,
    output: Annotated[
        Path,
        typer.Option("--output", "-o", help="PDF ve Excel çıktı klasörü."),
    ] = Path("pdfs"),
    excel_out: Annotated[
        Path | None,
        typer.Option("--excel-out", help="Özel Excel (.xlsx) çıktı dosya yolu."),
    ] = None,
    recursive: Annotated[
        bool,
        typer.Option("--recursive", "-r", help="Alt klasörleri de tara."),
    ] = False,
    all_xml: Annotated[
        bool,
        typer.Option("--all-xml", help="-KB-/-YB- berat dosya adı filtresini kapat."),
    ] = False,
    include_unsigned: Annotated[
        bool,
        typer.Option(
            "--include-unsigned",
            help="GİB onaylısı varken onaysız kopyayı da işle.",
        ),
    ] = False,
    landscape: Annotated[
        bool,
        typer.Option("--landscape", "-l", help="PDF sayfalarını yatay (landscape) üret."),
    ] = False,
    no_pdf: Annotated[
        bool,
        typer.Option("--no-pdf", help="PDF üretimini atla, sadece Excel raporu üret."),
    ] = False,
    no_excel: Annotated[
        bool,
        typer.Option("--no-excel", help="Excel raporunu atla, sadece PDF üret."),
    ] = False,
) -> None:
    """XML ve (iç içe) ZIP içindeki e-Defter Beratlarını PDF ve Excel'e dönüştürür."""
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
            task_id = progress.add_task("İşleniyor...", total=None)

            def on_done(idx: int, total: int, item: ConversionItemResult) -> None:
                progress.update(task_id, total=total, completed=idx)
                if item.success and item.output_path is not None:
                    progress.console.print(
                        f"[green]OK[/green]   ({item.duration_sec:.2f}s) "
                        f"{item.source_name} -> [cyan]{item.output_path.name}[/cyan]"
                    )
                elif item.success:
                    progress.console.print(
                        f"[green]OK[/green]   ({item.duration_sec:.2f}s) "
                        f"{item.source_name} (Excel kaydı)"
                    )
                else:
                    progress.console.print(
                        f"[red]HATA[/red] ({item.duration_sec:.2f}s) "
                        f"{item.source_name} -> [red]{item.error}[/red]"
                    )

            summary = convert_batch(
                target,
                output,
                xsl_path=xsl,
                excel_out=excel_out,
                recursive=recursive,
                all_xml=all_xml,
                include_unsigned=include_unsigned,
                landscape=landscape,
                generate_pdf=not no_pdf,
                generate_excel=not no_excel,
                on_item_done=on_done,
            )
    except (FileNotFoundError, ValueError) as exc:
        console.print(f"[red]HATA:[/red] {exc}")
        raise typer.Exit(code=1) from exc

    if summary.total_discovered == 0:
        console.print(
            f"[yellow]UYARI:[/yellow] İşlenecek Berat XML veya ZIP bulunamadı ({target})."
        )
        return

    failed_early = [r for r in summary.results if not r.success and r.output_path is None]
    if failed_early and summary.succeeded == 0:
        for err_item in failed_early:
            console.print(f"[red]HATA[/red] {err_item.source_name} -> [red]{err_item.error}[/red]")

    _render_summary(console, summary, output.expanduser().resolve(), no_pdf=no_pdf)

    if summary.failed > 0:
        raise typer.Exit(code=1)
