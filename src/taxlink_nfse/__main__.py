"""Permite executar a aplicação com ``python -m taxlink_nfse``.

Toda a implementação da linha de comando fica em ``cli.py``. Este arquivo é
mantido mínimo porque também é o ponto de entrada utilizado pelo PyInstaller.
"""

from taxlink_nfse.cli import main


if __name__ == "__main__":
    main()
