"""Testes da interface de linha de comando do TxLink."""

from __future__ import annotations

import unittest

from taxlink_nfse.cli import build_parser


class CliTests(unittest.TestCase):
    """Protege a disponibilidade dos comandos operacionais documentados."""

    def test_accepts_resync_mysql_command(self) -> None:
        """O comando de recuperação deve fazer parte da CLI instalada."""
        args = build_parser().parse_args(["resync-mysql"])

        self.assertEqual(args.command, "resync-mysql")


if __name__ == "__main__":
    unittest.main()
