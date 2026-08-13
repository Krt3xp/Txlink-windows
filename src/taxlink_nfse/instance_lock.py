"""Bloqueio de processo para proteger o SQLite contra execuções concorrentes."""

from __future__ import annotations

import os
from pathlib import Path
from types import TracebackType
from typing import IO


class AlreadyRunningError(RuntimeError):
    """Indica que outro processo TxLink já possui o arquivo de bloqueio."""
    pass


class InstanceLock:
    """Lock portátil; nesta versão Windows utiliza ``msvcrt.locking``."""
    def __init__(self, path: Path):
        """Define o arquivo auxiliar associado ao banco SQLite em uso."""
        self.path = path
        self._file: IO[bytes] | None = None

    def __enter__(self) -> "InstanceLock":
        """Abre e bloqueia o primeiro byte do arquivo sem aguardar."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._file = self.path.open("a+b")
        if self.path.stat().st_size == 0:
            self._file.write(b"0")
            self._file.flush()
        self._file.seek(0)
        try:
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(self._file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(self._file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            self._file.close()
            self._file = None
            raise AlreadyRunningError("Ja existe uma instancia do TaxLink em execucao.") from exc
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        """Libera o lock mesmo quando o ciclo termina com exceção."""
        if self._file is None:
            return
        try:
            self._file.seek(0)
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(self._file.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(self._file.fileno(), fcntl.LOCK_UN)
        finally:
            self._file.close()
            self._file = None
