"""Testes do formato de log apresentado no terminal e gravado em arquivo."""

from __future__ import annotations

import logging
import tempfile
import unittest
from logging.handlers import RotatingFileHandler
from pathlib import Path

from taxlink_nfse.logging_setup import configure_logging


class LoggingSetupTests(unittest.TestCase):
    def test_omits_internal_module_name_from_log_message(self) -> None:
        root = logging.getLogger()
        previous_handlers = root.handlers[:]
        previous_level = root.level
        root.handlers.clear()
        configured_handlers: list[logging.Handler] = []

        try:
            with tempfile.TemporaryDirectory() as temp_dir:
                log_path = Path(temp_dir) / "taxlink.log"
                configure_logging(log_path)
                configured_handlers = root.handlers[:]
                self.assertEqual(len(configured_handlers), 1)
                self.assertIsInstance(configured_handlers[0], RotatingFileHandler)

                try:
                    logging.getLogger("taxlink_nfse.cli").info(
                        "Proxima execucao diaria prevista para 2026-08-27 04:00:00."
                    )
                    for handler in configured_handlers:
                        handler.flush()

                    content = log_path.read_text(encoding="utf-8")
                    self.assertIn("INFO Proxima execucao diaria", content)
                    self.assertNotIn("taxlink_nfse.cli", content)
                finally:
                    root.handlers.clear()
                    for handler in configured_handlers:
                        handler.close()
        finally:
            root.handlers[:] = previous_handlers
            root.setLevel(previous_level)


if __name__ == "__main__":
    unittest.main()
