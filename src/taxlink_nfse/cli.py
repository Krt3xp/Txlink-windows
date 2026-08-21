"""Interface de linha de comando e orquestração do fluxo principal.

Este módulo não interpreta XML nem executa SQL diretamente. Sua função é ligar
configuração, importador, repositório SQLite e serviço de envio MySQL. Essa
separação mantém as regras testáveis sem depender de uma execução contínua.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import time

from taxlink_nfse.config import AppConfig
from taxlink_nfse.directory_importer import XmlDirectoryImporter
from taxlink_nfse.instance_lock import AlreadyRunningError, InstanceLock
from taxlink_nfse.logging_setup import configure_logging
from taxlink_nfse.mysql_delivery import MysqlDeliveryService
from taxlink_nfse.pdf_router import PdfDirectoryRouter
from taxlink_nfse.storage import SqliteRepository

logger = logging.getLogger(__name__)


def build_parser() -> argparse.ArgumentParser:
    """Define os comandos administrativos e operacionais do TxLink."""
    parser = argparse.ArgumentParser(
        prog="taxlink-nfse",
        description="Importa XMLs NFS-e e roteia PDFs fiscais por empresa/competencia",
    )
    parser.add_argument(
        "--config",
        default=os.environ.get("TAXLINK_NFSE_CONFIG", "config.toml"),
        help="Arquivo TOML de configuracao",
    )
    parser.add_argument("--verbose", action="store_true", help="Habilita logs detalhados")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("init-db", help="Cria a tabela SQLite")
    commands.add_parser("import-xml", help="Importa/atualiza os XMLs do diretorio")
    commands.add_parser("route-pdf", help="Copia PDFs do SAM para empresa/competencia")
    commands.add_parser("sync-mysql", help="Envia as linhas pendentes ao MySQL")
    commands.add_parser(
        "resync-mysql",
        help="Marca todas as notas como pendentes e reenvia ao MySQL",
    )
    commands.add_parser(
        "once", help="Roteia PDFs, importa XMLs e envia ao MySQL uma vez"
    )
    commands.add_parser("run", help="Executa o fluxo continuamente")
    commands.add_parser("status", help="Exibe totais e pendencias do SQLite")
    commands.add_parser("doctor", help="Valida configuracao, diretorio e SQLite")
    return parser


def main(argv: list[str] | None = None) -> None:
    """Ponto de entrada usado pelo executável e pelo comando instalado."""
    raise SystemExit(run(argv))


def run(argv: list[str] | None = None) -> int:
    """Executa o comando solicitado e devolve um código adequado ao Windows.

    Códigos principais: 0 para sucesso, 1 para falha de processamento e 2 para
    tentativa de iniciar uma segunda instância sobre o mesmo SQLite.
    """
    args = build_parser().parse_args(argv)
    try:
        config = AppConfig.load(args.config)
        configure_logging(config.pipeline.log_path, args.verbose)
        for unit in config.units:
            if unit.enabled and unit.start_year is None:
                logger.warning(
                    "Unidade %s ignorada: start_year nao configurado.", unit.code
                )
        repository = SqliteRepository(config.pipeline.database_path)

        # Estes comandos são somente administrativos e não precisam bloquear a
        # execução contínua. O SQLite é inicializado antes de qualquer consulta.
        if args.command in {"init-db", "status", "doctor"}:
            repository.initialize()
            if args.command == "init-db":
                print(repository.dump_status_json())
                return 0
            if args.command == "status":
                print(repository.dump_status_json())
                return 0
            return _doctor(config, repository)

        # Comandos que alteram dados compartilham um lock para impedir duas
        # instâncias importando/enviando simultaneamente.
        with InstanceLock(config.pipeline.database_path.with_suffix(".lock")):
            repository.initialize()
            if args.command == "import-xml":
                result = _import_xml(config, repository)
                print(json.dumps(result.as_dict(), ensure_ascii=False))
                return 1 if result.failed else 0
            if args.command == "route-pdf":
                result = _route_pdfs(config)
                print(json.dumps(result.as_dict(), ensure_ascii=False))
                return 1 if result.failed else 0
            if args.command == "sync-mysql":
                result = _sync_mysql(config, repository)
                print(json.dumps(result.as_dict(), ensure_ascii=False))
                return 0
            if args.command == "resync-mysql":
                if not config.mysql.enabled:
                    raise RuntimeError(
                        "resync-mysql requer mysql.enabled = true no config.toml"
                    )
                requeued = repository.mark_all_mysql_pending()
                # Se a conexão falhar daqui em diante, as linhas permanecem
                # pendentes e poderão ser enviadas com sync-mysql mais tarde.
                result = _sync_mysql(config, repository)
                print(
                    json.dumps(
                        {"requeued": requeued, "mysql": result.as_dict()},
                        ensure_ascii=False,
                    )
                )
                return 0
            if args.command == "once":
                result, failed = _run_cycle(config, repository)
                print(json.dumps(result, ensure_ascii=False))
                return 1 if failed else 0
            if args.command == "run":
                _run_forever(config, repository)
                return 0
        return 0
    except KeyboardInterrupt:
        print("TaxLink interrompido.")
        return 0
    except AlreadyRunningError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    except Exception as exc:
        print(f"Erro: {exc}", file=sys.stderr)
        return 1


def _import_xml(config: AppConfig, repository: SqliteRepository):
    """Executa apenas a etapa diretório -> SQLite."""
    return XmlDirectoryImporter(config.pipeline, config.units, repository).import_all()


def _sync_mysql(config: AppConfig, repository: SqliteRepository):
    """Executa apenas a etapa de envio das pendências SQLite -> MySQL."""
    return MysqlDeliveryService(config.mysql, repository).send_pending()


def _route_pdfs(config: AppConfig):
    """Executa a etapa SAM/PDF -> árvore contábil oficial."""
    return PdfDirectoryRouter(config.pdf_routing, config.units).route_all()


def _run_cycle(
    config: AppConfig, repository: SqliteRepository
) -> tuple[dict[str, object], bool]:
    """Executa uma rodada completa e reúne os resultados para log/terminal."""
    routed = _route_pdfs(config)
    imported = _import_xml(config, repository)
    delivered = _sync_mysql(config, repository)
    result = {
        "pdf": routed.as_dict(),
        "xml": imported.as_dict(),
        "mysql": delivered.as_dict(),
    }
    failed = bool(routed.failed or imported.failed)
    if failed:
        logger.warning(
            "Ciclo com falhas: %d erros PDF, %d erros XML, %d PDFs copiados, "
            "%d XMLs importados, %d ja processados, %d enviados",
            routed.failed,
            imported.failed,
            routed.copied,
            imported.inserted + imported.updated,
            imported.skipped,
            delivered.sent,
        )
    else:
        logger.info(
            "Ciclo concluido: %d PDFs copiados, %d duplicados, %d XMLs importados, "
            "%d ja processados, %d inalterados, %d enviados ao MySQL",
            routed.copied,
            routed.duplicates,
            imported.inserted + imported.updated,
            imported.skipped,
            imported.unchanged,
            delivered.sent,
        )
    return result, failed


def _run_forever(config: AppConfig, repository: SqliteRepository) -> None:
    """Mantém o robô ativo, repetindo ciclos no intervalo configurado."""
    dir_was_available = True
    dir_unavail_last_logged = 0.0
    while True:
        try:
            result, _ = _run_cycle(config, repository)
            xml_result = result.get("xml", {})
            dir_available = xml_result.get("directory_available", True)
            now = time.monotonic()
            if not dir_available and dir_was_available:
                # Transição disponível → indisponível: log imediato.
                logger.warning(
                    "Diretorio de XML ficou indisponivel: %s",
                    xml_result.get("directory", "?"),
                )
                dir_unavail_last_logged = now
            elif not dir_available and (now - dir_unavail_last_logged) >= 3600:
                # Ainda indisponível: repetir aviso no máximo a cada hora.
                logger.warning(
                    "Diretorio de XML continua indisponivel: %s",
                    xml_result.get("directory", "?"),
                )
                dir_unavail_last_logged = now
            elif dir_available and not dir_was_available:
                # Transição indisponível → disponível: log imediato.
                logger.info(
                    "Diretorio de XML voltou a ficar disponivel: %s",
                    xml_result.get("directory", "?"),
                )
            dir_was_available = dir_available
        except Exception:
            logger.exception("Falha no ciclo do TaxLink")
        # Mesmo quando um ciclo falha, o processo permanece vivo e tenta outra
        # vez. Isso permite recuperação automática após quedas de rede/MySQL.
        time.sleep(config.pipeline.scan_interval_seconds)


def _doctor(config: AppConfig, repository: SqliteRepository) -> int:
    """Faz verificações seguras de pré-requisitos sem importar ou enviar notas."""
    failures: list[str] = []
    integrity = repository.integrity_check()
    if integrity == "ok":
        print(f"OK banco SQLite: {config.pipeline.database_path}")
    else:
        failures.append(f"integridade do SQLite: {integrity}")

    if config.pipeline.xml_directory.is_dir():
        print(f"OK diretorio XML: {config.pipeline.xml_directory}")
    else:
        failures.append(f"diretorio XML indisponivel: {config.pipeline.xml_directory}")

    if config.pdf_routing.enabled:
        if config.pdf_routing.source_directory.is_dir():
            print(f"OK diretorio PDF: {config.pdf_routing.source_directory}")
        else:
            failures.append(
                f"diretorio PDF indisponivel: {config.pdf_routing.source_directory}"
            )
        if config.pdf_routing.destination_root.is_dir():
            print(f"OK raiz de destino PDF: {config.pdf_routing.destination_root}")
        else:
            failures.append(
                "raiz de destino PDF indisponivel: "
                f"{config.pdf_routing.destination_root}"
            )
        try:
            import pypdf  # noqa: F401
        except ImportError:
            failures.append("dependencia pypdf ausente")
    else:
        print("AVISO roteamento de PDF desabilitado na configuracao")

    if config.mysql.enabled and os.environ.get(config.mysql.password_env) is None:
        failures.append(f"variavel de senha MySQL ausente: {config.mysql.password_env}")
    elif config.mysql.enabled:
        print(f"OK configuracao MySQL: {config.mysql.database}.{config.mysql.table}")
        try:
            import pymysql
            password = os.environ.get(config.mysql.password_env)
            conn = pymysql.connect(
                host=config.mysql.host,
                port=config.mysql.port,
                user=config.mysql.username,
                password=password,
                database=config.mysql.database,
                charset="utf8mb4",
                connect_timeout=config.mysql.connect_timeout_seconds,
            )
            try:
                with conn.cursor() as cursor:
                    cursor.execute("SELECT 1")
                print(f"OK conexao MySQL: {config.mysql.host}:{config.mysql.port}")
                with conn.cursor() as cursor:
                    cursor.execute("SHOW TABLES LIKE %s", (config.mysql.table,))
                    if cursor.fetchone():
                        print(f"OK tabela MySQL: {config.mysql.table}")
                    else:
                        failures.append(
                            f"tabela MySQL nao encontrada: {config.mysql.table}"
                        )
            finally:
                conn.close()
        except Exception as exc:
            failures.append(f"conexao MySQL falhou: {exc}")
    else:
        print("AVISO envio MySQL desabilitado na configuracao")

    for failure in failures:
        print(f"FALHA {failure}", file=sys.stderr)
    return 1 if failures else 0


if __name__ == "__main__":
    main()
