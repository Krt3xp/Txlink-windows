"""Testes da interface de linha de comando do TxLink."""

from __future__ import annotations

import unittest
import tempfile
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from taxlink_nfse.cli import (
    _format_cycle_summary,
    _run_cycle,
    _run_daily_attempt,
    build_parser,
)
from taxlink_nfse.storage import SqliteRepository
from tests.helpers import write_config


class CliTests(unittest.TestCase):
    """Protege a disponibilidade dos comandos operacionais documentados."""

    def test_accepts_resync_mysql_command(self) -> None:
        """O comando de recuperação deve fazer parte da CLI instalada."""
        args = build_parser().parse_args(["resync-mysql"])

        self.assertEqual(args.command, "resync-mysql")

    def test_accepts_route_pdf_command(self) -> None:
        """O roteamento também deve poder ser validado fora do ciclo diário."""
        args = build_parser().parse_args(["route-pdf"])

        self.assertEqual(args.command, "route-pdf")

    def test_accepts_separate_daily_runner_without_changing_continuous_run(self) -> None:
        """Os dois modos de execução permanecem disponíveis após a integração."""
        self.assertEqual(build_parser().parse_args(["run"]).command, "run")
        self.assertEqual(
            build_parser().parse_args(["run-daily"]).command,
            "run-daily",
        )

    def test_cycle_routes_pdfs_even_when_mysql_is_unavailable(self) -> None:
        """A quarta etapa não pode ser bloqueada por uma falha de rede na terceira."""
        calls: list[str] = []
        imported = SimpleNamespace(
            failed=0,
            inserted=1,
            updated=0,
            unchanged=0,
            as_dict=lambda: {"inserted": 1},
        )
        routed = SimpleNamespace(
            failed=0,
            moved=1,
            as_dict=lambda: {"moved": 1},
        )

        def import_xml(*_args):
            calls.append("xml")
            return imported

        def sync_mysql(*_args):
            calls.append("mysql")
            raise ConnectionError("MySQL indisponível")

        def route_pdfs(*_args):
            calls.append("pdf")
            return routed

        with self.assertLogs("taxlink_nfse.cli", level="WARNING"):
            with (
                patch("taxlink_nfse.cli._import_xml", side_effect=import_xml),
                patch("taxlink_nfse.cli._sync_mysql", side_effect=sync_mysql),
                patch("taxlink_nfse.cli._route_pdfs", side_effect=route_pdfs),
            ):
                result, failed = _run_cycle(SimpleNamespace(), SimpleNamespace())

        self.assertEqual(calls, ["xml", "mysql", "pdf"])
        self.assertTrue(failed)
        self.assertEqual(result["pdf"], {"moved": 1})

    def test_cycle_can_run_with_only_pdf_enabled(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            config = write_config(root, xml_enabled=False, pdf_enabled=True)
            config.pdf_router.source_directory.mkdir()
            repository = SqliteRepository(config.pipeline.database_path)
            repository.initialize()

            result, failed = _run_cycle(config, repository)

            self.assertFalse(failed)
            self.assertFalse(result["xml"]["enabled"])
            self.assertFalse(result["mysql"]["enabled"])
            self.assertTrue(result["pdf"]["enabled"])

    def test_formats_successful_cycle_as_numbered_lines(self) -> None:
        summary = _format_cycle_summary(
            {
                "xml": {
                    "enabled": True,
                    "directory": r"C:\SAAM\XML\XML NFSE",
                    "scanned": 8,
                    "inserted": 3,
                    "updated": 1,
                    "skipped": 3,
                    "unchanged": 1,
                    "failed": 0,
                },
                "mysql": {"enabled": True, "sent": 4, "pending": 0},
                "pdf": {
                    "enabled": True,
                    "directory": r"C:\SAAM\PDF",
                    "scanned": 6,
                    "moved": 4,
                    "ignored": 1,
                    "failed": 0,
                },
            },
            False,
            next_daily_run=datetime(2026, 8, 27, 4, 0),
        )

        lines = summary.splitlines()
        self.assertIn("1 - [SUCESSO] XMLs: 8 lidos, 4 importados", lines[2])
        self.assertEqual(lines[3], r"    Origem dos XMLs: C:\SAAM\XML\XML NFSE")
        self.assertIn(
            "2 - [SUCESSO] Portal Contratos.net: 4 XMLs enviados", lines[4]
        )
        self.assertIn("3 - [SUCESSO] PDFs: 6 lidos, 4 movidos", lines[5])
        self.assertEqual(lines[6], r"    Origem dos PDFs: C:\SAAM\PDF")
        self.assertEqual(
            lines[7],
            "4 - [AGENDADO] Próxima execução diária prevista para "
            "2026-08-27 04:00:00.",
        )
        self.assertEqual(lines[-1], "Resultado final: SUCESSO")

    def test_formats_failures_and_disabled_steps(self) -> None:
        summary = _format_cycle_summary(
            {
                "xml": {
                    "enabled": False,
                    "directory": r"C:\SAAM\XML\XML NFSE",
                },
                "mysql": {"error": "portal indisponível"},
                "pdf": {
                    "enabled": True,
                    "directory": r"C:\SAAM\PDF",
                    "scanned": 2,
                    "moved": 1,
                    "ignored": 0,
                    "failed": 1,
                    "errors": ["nota.pdf: destino indisponível"],
                },
            },
            True,
        )

        self.assertIn("1 - [DESATIVADO] XMLs", summary)
        self.assertNotIn("Origem dos XMLs", summary)
        self.assertIn("2 - [FALHA] Portal Contratos.net", summary)
        self.assertIn("Erro: portal indisponível", summary)
        self.assertIn("3 - [FALHA] PDFs", summary)
        self.assertIn(r"Origem dos PDFs: C:\SAAM\PDF", summary)
        self.assertIn("Erro: nota.pdf: destino indisponível", summary)
        self.assertTrue(summary.endswith("Resultado final: FALHA"))

    def test_daily_attempt_runs_only_once_after_restart(self) -> None:
        """Duas entradas no mesmo dia compartilham a reserva persistente."""
        with tempfile.TemporaryDirectory() as temp_dir:
            config = write_config(Path(temp_dir))
            repository = SqliteRepository(config.pipeline.database_path)
            repository.initialize()
            now = datetime(2026, 8, 21, 10, 0)
            result = {"pdf": {}, "xml": {}, "mysql": {}}

            with patch("taxlink_nfse.cli._run_cycle", return_value=(result, False)) as cycle:
                self.assertTrue(_run_daily_attempt(config, repository, now=now))
                self.assertFalse(_run_daily_attempt(config, repository, now=now))

            cycle.assert_called_once_with(config, repository)
            self.assertEqual(
                repository.status()["ultima_execucao_diaria"]["status"],
                "SUCESSO",
            )

    def test_failed_daily_attempt_is_not_repeated_on_same_date(self) -> None:
        """Uma exceção também consome a tentativa diária configurada."""
        with tempfile.TemporaryDirectory() as temp_dir:
            config = write_config(Path(temp_dir))
            repository = SqliteRepository(config.pipeline.database_path)
            repository.initialize()
            now = datetime(2026, 8, 21, 10, 0)

            with patch("taxlink_nfse.cli._run_cycle", side_effect=RuntimeError("offline")):
                self.assertTrue(_run_daily_attempt(config, repository, now=now))
                self.assertFalse(_run_daily_attempt(config, repository, now=now))

            self.assertEqual(
                repository.status()["ultima_execucao_diaria"]["status"],
                "FALHA",
            )


if __name__ == "__main__":
    unittest.main()
