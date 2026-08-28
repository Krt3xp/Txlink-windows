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
from datetime import datetime, time as clock_time, timedelta
from pathlib import Path

from taxlink_nfse.config import AppConfig
from taxlink_nfse.directory_importer import XmlDirectoryImporter
from taxlink_nfse.instance_lock import AlreadyRunningError, InstanceLock
from taxlink_nfse.logging_setup import configure_logging
from taxlink_nfse.mysql_delivery import MysqlDeliveryService
from taxlink_nfse.pdf_router import PdfInvoiceRouter
from taxlink_nfse.storage import SqliteRepository

logger = logging.getLogger(__name__)


def build_parser() -> argparse.ArgumentParser:
    """Define os comandos administrativos e operacionais do TxLink."""
    parser = argparse.ArgumentParser(
        prog="taxlink-nfse",
        description="Importa XMLs NFS-e, entrega ao portal Contratos.net e roteia PDFs",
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
    commands.add_parser(
        "sync-mysql", help="Envia as linhas pendentes ao portal Contratos.net"
    )
    commands.add_parser(
        "resync-mysql",
        help="Marca todas as notas como pendentes e reenvia ao portal Contratos.net",
    )
    commands.add_parser("route-pdf", help="Move PDFs para a estrutura por competencia")
    commands.add_parser(
        "once", help="Executa XML -> SQLite -> portal Contratos.net -> PDFs uma vez"
    )
    commands.add_parser("run", help="Executa o fluxo continuamente")
    commands.add_parser(
        "run-daily",
        help="Executa no máximo um ciclo por dia e aguarda o horário configurado",
    )
    commands.add_parser("status", help="Exibe totais e pendencias do SQLite")
    commands.add_parser("doctor", help="Valida configuracao, diretorios e destinos")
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
            if args.command == "route-pdf":
                result = _route_pdfs(config)
                print(json.dumps(result.as_dict(), ensure_ascii=False))
                return 1 if result.failed else 0
            if args.command == "once":
                result, failed = _run_cycle(config, repository)
                print(_format_cycle_summary(result, failed))
                return 1 if failed else 0
            if args.command == "run":
                _run_forever(config, repository)
                return 0
            if args.command == "run-daily":
                _run_daily_forever(config, repository)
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
    return XmlDirectoryImporter(config.xml_router, config.units, repository).import_all()


def _sync_mysql(config: AppConfig, repository: SqliteRepository):
    """Executa apenas a etapa de envio das pendências SQLite -> MySQL."""
    return MysqlDeliveryService(config.mysql, repository).send_pending()


def _route_pdfs(config: AppConfig):
    """Executa apenas a movimentação SAAM PDF -> estrutura oficial por competência."""
    return PdfInvoiceRouter(config.pdf_router, config.units).route_all()


def _run_cycle(
    config: AppConfig, repository: SqliteRepository
) -> tuple[dict[str, object], bool]:
    """Executa as quatro etapas; o roteamento de PDFs independe do portal."""
    imported = _import_xml(config, repository)
    mysql_failed = False
    mysql_sent = 0
    try:
        delivered = _sync_mysql(config, repository)
        mysql_result: dict[str, object] = delivered.as_dict()
        mysql_sent = delivered.sent
    except Exception as exc:
        # A indisponibilidade do MySQL não deve bloquear o arquivo oficial de
        # PDFs. As linhas permanecem pendentes no SQLite para a próxima rodada.
        mysql_failed = True
        mysql_result = {"error": str(exc)}
        logger.exception(
            "Falha no envio ao portal Contratos.net; o roteamento de PDFs continuará"
        )

    routed = _route_pdfs(config)
    result = {
        "xml": imported.as_dict(),
        "mysql": mysql_result,
        "pdf": routed.as_dict(),
    }
    failed = bool(imported.failed or mysql_failed or routed.failed)
    if failed:
        logger.warning(
            "Ciclo com falhas: xml_erros=%d mysql_erro=%s pdf_erros=%d "
            "importados=%d enviados=%d pdfs_movidos=%d",
            imported.failed,
            mysql_failed,
            routed.failed,
            imported.inserted + imported.updated,
            mysql_sent,
            routed.moved,
        )
    else:
        logger.info(
            "Ciclo concluido: %d importados, %d XMLs inalterados, "
            "%d enviados ao portal Contratos.net, %d PDFs movidos",
            imported.inserted + imported.updated,
            imported.unchanged,
            mysql_sent,
            routed.moved,
        )
    return result, failed


def _format_cycle_summary(
    result: dict[str, object],
    failed: bool,
    *,
    next_daily_run: datetime | None = None,
) -> str:
    """Apresenta cada etapa em uma linha e preserva os detalhes das falhas."""
    xml = dict(result.get("xml") or {})
    portal = dict(result.get("mysql") or {})
    pdf = dict(result.get("pdf") or {})

    lines = ["Resumo da execução", ""]
    lines.extend(_format_xml_summary(xml))
    lines.extend(_format_portal_summary(portal))
    lines.extend(_format_pdf_summary(pdf))
    if next_daily_run is not None:
        lines.append(_format_next_daily_run(next_daily_run))
    lines.extend(("", f"Resultado final: {'FALHA' if failed else 'SUCESSO'}"))
    return "\n".join(lines)


def _format_unexpected_failure(
    error: Exception,
    *,
    next_daily_run: datetime | None = None,
) -> str:
    """Mantém uma mensagem final legível quando o ciclo falha fora das etapas."""
    lines = [
        "Resumo da execução",
        "",
        "1 - [FALHA] Execução interrompida antes de concluir todas as etapas.",
        f"    Erro: {error}",
    ]
    if next_daily_run is not None:
        lines.append(_format_next_daily_run(next_daily_run))
    lines.extend(("", "Resultado final: FALHA"))
    return "\n".join(lines)


def _format_next_daily_run(target: datetime) -> str:
    """Formata o próximo agendamento como a quarta linha do resumo diário."""
    return (
        "4 - [AGENDADO] Próxima execução diária prevista para "
        f"{target.isoformat(' ')}."
    )


def _format_xml_summary(result: dict[str, object]) -> list[str]:
    if not result.get("enabled", True):
        return ["1 - [DESATIVADO] XMLs: etapa não executada."]
    failed = _result_count(result, "failed")
    status = "FALHA" if failed else "SUCESSO"
    imported = _result_count(result, "inserted") + _result_count(result, "updated")
    unchanged = _result_count(result, "skipped") + _result_count(result, "unchanged")
    line = (
        f"1 - [{status}] XMLs: {_result_count(result, 'scanned')} lidos, "
        f"{imported} importados, {unchanged} já processados ou inalterados, "
        f"{failed} falhas."
    )
    details = _format_source_directory(result, "XMLs")
    return [line, *details, *_format_error_details(result)]


def _format_portal_summary(result: dict[str, object]) -> list[str]:
    if "error" in result:
        return [
            "2 - [FALHA] Portal Contratos.net: nenhum envio confirmado nesta etapa.",
            f"    Erro: {result['error']}",
        ]
    if not result.get("enabled", True):
        return ["2 - [DESATIVADO] Portal Contratos.net: etapa não executada."]
    return [
        "2 - [SUCESSO] Portal Contratos.net: "
        f"{_result_count(result, 'sent')} XMLs enviados, "
        f"{_result_count(result, 'pending')} pendentes."
    ]


def _format_pdf_summary(result: dict[str, object]) -> list[str]:
    if not result.get("enabled", True):
        return ["3 - [DESATIVADO] PDFs: etapa não executada."]
    failed = _result_count(result, "failed")
    status = "FALHA" if failed else "SUCESSO"
    line = (
        f"3 - [{status}] PDFs: {_result_count(result, 'scanned')} lidos, "
        f"{_result_count(result, 'moved')} movidos para o destino, "
        f"{_result_count(result, 'ignored')} ignorados, {failed} falhas."
    )
    details = _format_source_directory(result, "PDFs")
    return [line, *details, *_format_error_details(result)]


def _format_source_directory(result: dict[str, object], document_type: str) -> list[str]:
    """Exibe a origem somente para uma etapa habilitada e com caminho informado."""
    directory = str(result.get("directory", "")).strip()
    return [f"    Origem dos {document_type}: {directory}"] if directory else []


def _format_error_details(result: dict[str, object]) -> list[str]:
    errors = result.get("errors") or []
    if not isinstance(errors, list):
        return []
    return [f"    Erro: {error}" for error in errors]


def _result_count(result: dict[str, object], key: str) -> int:
    """Normaliza contadores ausentes dos resultados parciais para zero."""
    return int(result.get(key, 0) or 0)


def _run_forever(config: AppConfig, repository: SqliteRepository) -> None:
    """Mantém o robô ativo, repetindo ciclos no intervalo configurado."""
    dir_was_available = True
    dir_unavail_last_logged = 0.0
    while True:
        try:
            result, failed = _run_cycle(config, repository)
            print(_format_cycle_summary(result, failed))
            xml_result = result.get("xml", {})
            if xml_result.get("enabled", True):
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
        except Exception as exc:
            logger.exception("Falha no ciclo do TaxLink")
            print(_format_unexpected_failure(exc))
        # Mesmo quando um ciclo falha, o processo permanece vivo e tenta outra
        # vez. Isso permite recuperação automática após quedas de rede/MySQL.
        time.sleep(config.pipeline.scan_interval_seconds)


def _run_daily_forever(config: AppConfig, repository: SqliteRepository) -> None:
    """Executa uma única tentativa por data local e aguarda o dia seguinte."""
    while True:
        try:
            _run_daily_attempt(config, repository)
        except Exception:
            logger.exception("Falha ao controlar a execucao diaria do TaxLink")
            # A reserva não pôde ser confirmada; uma nova tentativa curta
            # permite recuperar falhas transitórias do disco ou da rede.
            time.sleep(60.0)
            continue
        _wait_for_next_daily_time(config.pipeline.daily_run_time)


def _run_daily_attempt(
    config: AppConfig,
    repository: SqliteRepository,
    *,
    now: datetime | None = None,
) -> bool:
    """Reserva e executa a tentativa do dia; retorna falso se ela já existia."""
    run_date = (now or datetime.now()).date()
    next_daily_run = datetime.combine(
        run_date + timedelta(days=1),
        config.pipeline.daily_run_time,
    )
    if not repository.claim_daily_run(run_date):
        logger.info("Execucao diaria de %s ja registrada; ciclo ignorado.", run_date)
        return False

    logger.info("Iniciando execucao diaria de %s.", run_date)
    try:
        result, failed = _run_cycle(config, repository)
    except Exception as exc:
        repository.finish_daily_run(
            run_date,
            succeeded=False,
            details=json.dumps({"error": str(exc)}, ensure_ascii=False),
        )
        logger.exception("Execucao diaria de %s falhou.", run_date)
        print(
            _format_unexpected_failure(
                exc,
                next_daily_run=next_daily_run,
            )
        )
    else:
        repository.finish_daily_run(
            run_date,
            succeeded=not failed,
            details=json.dumps(result, ensure_ascii=False),
        )
        print(
            _format_cycle_summary(
                result,
                failed,
                next_daily_run=next_daily_run,
            )
        )
    return True


def _wait_for_next_daily_time(daily_run_time: clock_time) -> None:
    """Espera o horário do dia seguinte, revendo o relógio a cada minuto."""
    target_date = datetime.now().date() + timedelta(days=1)
    target = datetime.combine(target_date, daily_run_time)
    logger.info("Proxima execucao diaria prevista para %s.", target.isoformat(" "))
    while True:
        remaining = (target - datetime.now()).total_seconds()
        if remaining <= 0:
            return
        time.sleep(min(remaining, 60.0))


def _doctor(config: AppConfig, repository: SqliteRepository) -> int:
    """Faz verificações seguras de pré-requisitos sem importar ou enviar notas."""
    failures: list[str] = []
    integrity = repository.integrity_check()
    if integrity == "ok":
        print(f"OK banco SQLite: {config.pipeline.database_path}")
    else:
        failures.append(f"integridade do SQLite: {integrity}")

    if not config.xml_router.enabled:
        print("AVISO importacao de XML desabilitada na configuracao")
    elif config.xml_router.source_directory.is_dir():
        print(f"OK diretorio XML: {config.xml_router.source_directory}")
    else:
        failures.append(
            f"diretorio XML indisponivel: {config.xml_router.source_directory}"
        )

    if config.pdf_router.enabled:
        if config.pdf_router.source_directory.is_dir():
            print(f"OK diretorio PDF: {config.pdf_router.source_directory}")
        else:
            failures.append(
                f"diretorio PDF indisponivel: {config.pdf_router.source_directory}"
            )
        destination_roots = {
            _pdf_destination_static_root(unit.pdf_destination_path)
            for unit in config.units
            if unit.pdf_enabled and unit.pdf_destination_path is not None
        }
        for destination_root in sorted(destination_roots):
            if destination_root.is_dir():
                print(f"OK destino PDF: {destination_root}")
            else:
                failures.append(
                    f"destino PDF indisponivel: {destination_root}"
                )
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


def _pdf_destination_static_root(template: Path) -> Path:
    """Retorna a parte do destino anterior ao primeiro marcador variável."""
    current = Path(template.anchor)
    for component in template.parts[1:]:
        if component in {"YYYY", "MM"}:
            break
        current /= component
    return current


if __name__ == "__main__":
    main()
