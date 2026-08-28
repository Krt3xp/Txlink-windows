"""Configuração centralizada dos logs do terminal e do arquivo rotativo."""

from __future__ import annotations

import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path


def configure_logging(log_path: Path, verbose: bool = False) -> None:
    """Configura logging sem permitir crescimento ilimitado do arquivo.

    São mantidos até dez arquivos de 10 MB. Os detalhes operacionais ficam
    somente no arquivo; a CLI reserva o console para os resumos finais.
    """
    log_path.parent.mkdir(parents=True, exist_ok=True)
    level = logging.DEBUG if verbose else logging.INFO
    formatter = logging.Formatter(
        fmt="%(asctime)s %(levelname)s %(message)s",
        datefmt="%Y-%m-%dT%H:%M:%S%z",
    )
    root = logging.getLogger()
    root.setLevel(level)
    # Evita duplicar mensagens se a função for chamada mais de uma vez em testes.
    root.handlers.clear()

    file_handler = RotatingFileHandler(
        log_path, maxBytes=10 * 1024 * 1024, backupCount=10, encoding="utf-8"
    )
    file_handler.setFormatter(formatter)
    root.addHandler(file_handler)
