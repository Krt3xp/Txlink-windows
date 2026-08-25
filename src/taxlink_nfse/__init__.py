"""Núcleo do TxLink NFS-e para Windows.

A aplicação executa um fluxo deliberadamente pequeno: lê XMLs produzidos pelo
SAAM, consolida as notas no SQLite local, sincroniza as pendências com o MySQL
e roteia os PDFs para a estrutura oficial por competência.
O número abaixo identifica esta versão do código e não a estrutura do banco.
"""

__version__ = "1.4.0"
