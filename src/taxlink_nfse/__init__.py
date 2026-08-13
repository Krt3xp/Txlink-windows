"""Núcleo do TxLink NFS-e para Windows.

A aplicação executa um fluxo deliberadamente pequeno: lê XMLs produzidos pelo
SAAM, consolida as notas no SQLite local e sincroniza as pendências com o MySQL.
O número abaixo identifica esta versão do código e não a estrutura do banco.
"""

__version__ = "1.2.0"
