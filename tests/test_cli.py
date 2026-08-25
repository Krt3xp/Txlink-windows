"""Testes da interface de linha de comando do TxLink."""

from __future__ import annotations

import unittest
import tempfile
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from taxlink_nfse.cli import _run_cycle, _run_daily_attempt, build_parser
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
            copied=1,
            unchanged=0,
            as_dict=lambda: {"copied": 1},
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
        self.assertEqual(result["pdf"], {"copied": 1})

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
