"""Assistente autocontido para instalar o TxLink no Windows."""

from __future__ import annotations

import ctypes
import getpass
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import traceback
import winreg
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path


APP_VERSION = "1.4.0"
MYSQL_PASSWORD_ENV = "TAXLINK_MYSQL_PASSWORD"
TASK_NAME = "TaxLink NFS-e Collector"

PAYLOAD_FILES = (
    Path("dist/taxlink-nfse.exe"),
    Path("dist/taxlink-nfse-service.exe"),
    Path("scripts/install-task.ps1"),
    Path("scripts/uninstall-task.ps1"),
    Path("scripts/monitor.ps1"),
    Path("scripts/create-nf-importada-mysql.sql"),
    Path("Abrir-Monitor.cmd"),
    Path("config.example.toml"),
    Path("README.md"),
)


@dataclass(frozen=True, slots=True)
class InstallerValues:
    """Valores validados que serão gravados na instalação."""

    install_directory: Path
    xml_directory: Path
    daily_at: str
    install_task: bool
    pdf_enabled: bool
    pdf_source_directory: Path
    pdf_destination_root: Path
    mysql_enabled: bool
    mysql_host: str
    mysql_port: int
    mysql_database: str
    mysql_username: str
    mysql_password: str
    mysql_table: str
    unit_code: str
    system_unit_id: int | None
    start_year: int
    unit_tax_id: str
    unit_name: str
    pdf_source_aliases: tuple[str, ...]
    pdf_destination_folder: str


def _toml_string(value: object) -> str:
    """Produz uma string TOML básica com escape para caminhos Windows."""
    text = str(value)
    escaped = (
        text.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\r", "\\r")
        .replace("\n", "\\n")
    )
    return f'"{escaped}"'


def normalize_cnpj(value: object) -> str:
    """Remove pontuação e exige os 14 dígitos usados no roteamento da unidade."""
    return re.sub(r"\D", "", str(value or ""))


def validate_values(raw: dict[str, object]) -> InstallerValues:
    """Valida a tela antes de criar arquivos ou registrar a tarefa."""
    install_directory = Path(str(raw["install_directory"])).expanduser()
    if not install_directory.is_absolute() or install_directory == Path(
        install_directory.anchor
    ):
        raise ValueError("Escolha uma pasta absoluta, sem usar a raiz do disco.")

    xml_directory = Path(str(raw["xml_directory"])).expanduser()
    if not xml_directory.is_absolute():
        raise ValueError("O diretório do SAAM deve ser um caminho absoluto.")
    if not xml_directory.is_dir():
        raise ValueError(f"Diretório do SAAM não encontrado: {xml_directory}")

    daily_at = str(raw["daily_at"]).strip()
    try:
        parsed_daily_at = datetime.strptime(daily_at, "%H:%M")
    except ValueError as exc:
        raise ValueError("O horário deve usar o formato HH:mm, por exemplo 02:00.") from exc
    daily_at = parsed_daily_at.strftime("%H:%M")

    pdf_enabled = bool(raw.get("pdf_enabled", False))
    pdf_source_directory = Path(
        str(raw.get("pdf_source_directory", r"C:\SAAM\PDF"))
    ).expanduser()
    pdf_destination_root = Path(
        str(raw.get("pdf_destination_root", r"X:\AGIR"))
    ).expanduser()
    if pdf_enabled and not pdf_source_directory.is_absolute():
        raise ValueError("A origem dos PDFs deve ser um caminho absoluto.")
    if pdf_enabled and not pdf_source_directory.is_dir():
        raise ValueError(f"Diretório de PDFs não encontrado: {pdf_source_directory}")
    if pdf_enabled and not pdf_destination_root.is_absolute():
        raise ValueError("O destino dos PDFs deve ser um caminho absoluto.")

    mysql_enabled = bool(raw["mysql_enabled"])
    mysql_host = str(raw["mysql_host"]).strip()
    mysql_database = str(raw["mysql_database"]).strip()
    mysql_username = str(raw["mysql_username"]).strip()
    mysql_password = str(raw["mysql_password"])
    mysql_table = str(raw["mysql_table"]).strip()
    try:
        mysql_port = int(str(raw["mysql_port"]).strip())
    except ValueError as exc:
        raise ValueError("A porta MySQL deve ser um número inteiro.") from exc
    if not 1 <= mysql_port <= 65535:
        raise ValueError("A porta MySQL deve estar entre 1 e 65535.")
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", mysql_table):
        raise ValueError("A tabela MySQL deve conter somente letras, números e underscore.")
    if mysql_enabled and not all(
        (mysql_host, mysql_database, mysql_username, mysql_password)
    ):
        raise ValueError("Preencha host, banco, usuário e senha para habilitar o MySQL.")

    unit_code = str(raw["unit_code"]).strip()
    unit_name = str(raw["unit_name"]).strip()
    unit_tax_id = normalize_cnpj(raw["unit_tax_id"])
    system_unit_id_text = str(raw.get("system_unit_id", "")).strip()
    try:
        system_unit_id = int(system_unit_id_text) if system_unit_id_text else None
    except ValueError as exc:
        raise ValueError("O system_unit_id deve ser um número inteiro.") from exc
    try:
        start_year = int(str(raw.get("start_year", datetime.now().year)).strip())
    except ValueError as exc:
        raise ValueError("O ano inicial deve possuir quatro dígitos.") from exc
    if not unit_code or not unit_name:
        raise ValueError("Preencha o código e o nome da unidade.")
    if system_unit_id is not None and system_unit_id <= 0:
        raise ValueError("O system_unit_id deve ser maior que zero.")
    if not 1000 <= start_year <= 9999:
        raise ValueError("O ano inicial deve possuir quatro dígitos.")
    if len(unit_tax_id) != 14:
        raise ValueError("O CNPJ da unidade deve possuir 14 dígitos.")
    aliases_raw = str(raw.get("pdf_source_aliases", ""))
    pdf_source_aliases = tuple(
        alias.strip() for alias in aliases_raw.split(",") if alias.strip()
    )
    pdf_destination_folder = str(raw.get("pdf_destination_folder", "")).strip()
    if pdf_enabled and not pdf_destination_folder:
        raise ValueError("Informe o nome da pasta de destino da empresa.")
    if pdf_destination_folder and (
        pdf_destination_folder in {".", ".."}
        or Path(pdf_destination_folder).name != pdf_destination_folder
        or any(char in pdf_destination_folder for char in '<>:"/\\|?*')
        or pdf_destination_folder.endswith((" ", "."))
    ):
        raise ValueError("O nome da pasta de destino da empresa é inválido.")

    return InstallerValues(
        install_directory=install_directory,
        xml_directory=xml_directory,
        daily_at=daily_at,
        install_task=bool(raw["install_task"]),
        pdf_enabled=pdf_enabled,
        pdf_source_directory=pdf_source_directory,
        pdf_destination_root=pdf_destination_root,
        mysql_enabled=mysql_enabled,
        mysql_host=mysql_host,
        mysql_port=mysql_port,
        mysql_database=mysql_database,
        mysql_username=mysql_username,
        mysql_password=mysql_password,
        mysql_table=mysql_table,
        unit_code=unit_code,
        system_unit_id=system_unit_id,
        start_year=start_year,
        unit_tax_id=unit_tax_id,
        unit_name=unit_name,
        pdf_source_aliases=pdf_source_aliases,
        pdf_destination_folder=pdf_destination_folder,
    )


def build_config(values: InstallerValues) -> str:
    """Monta o config.toml completo sem incluir a senha do MySQL."""
    enabled = "true" if values.mysql_enabled else "false"
    pdf_enabled = "true" if values.pdf_enabled else "false"
    pdf_aliases = ", ".join(_toml_string(alias) for alias in values.pdf_source_aliases)
    legacy_id = (
        f"system_unit_id = {values.system_unit_id}\n"
        if values.system_unit_id is not None
        else ""
    )
    return f"""[pipeline]
database_path = "data/taxlink-nfse.sqlite3"
log_path = "logs/taxlink-nfse.log"
xml_directory = {_toml_string(values.xml_directory)}
scan_interval_seconds = 60
daily_run_time = {_toml_string(values.daily_at)}
recursive = true

[pdf_router]
enabled = {pdf_enabled}
source_directory = {_toml_string(values.pdf_source_directory)}
destination_root = {_toml_string(values.pdf_destination_root)}
recursive = true

[mysql]
enabled = {enabled}
host = {_toml_string(values.mysql_host)}
port = {values.mysql_port}
database = {_toml_string(values.mysql_database)}
username = {_toml_string(values.mysql_username)}
password_env = "{MYSQL_PASSWORD_ENV}"
table = {_toml_string(values.mysql_table)}
connect_timeout_seconds = 15
batch_size = 100

[[units]]
code = {_toml_string(values.unit_code)}
{legacy_id}start_year = {values.start_year}
tax_id = {_toml_string(values.unit_tax_id)}
name = {_toml_string(values.unit_name)}
enabled = true
pdf_source_aliases = [{pdf_aliases}]
pdf_destination_folder = {_toml_string(values.pdf_destination_folder)}
destination_name = {_toml_string(values.pdf_destination_folder or values.unit_name)}
"""


def _payload_root() -> Path:
    """Localiza os arquivos incorporados ou a raiz do projeto em desenvolvimento."""
    if getattr(sys, "frozen", False):
        return Path(getattr(sys, "_MEIPASS")) / "payload"
    return Path(__file__).resolve().parents[2]


def copy_payload(destination: Path) -> None:
    """Copia somente os artefatos necessários para executar e administrar o TxLink."""
    source_root = _payload_root()
    for relative_path in PAYLOAD_FILES:
        source = source_root / relative_path
        if not source.is_file():
            raise FileNotFoundError(f"Arquivo do instalador não encontrado: {source}")
        target = destination / relative_path
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)


def write_config(values: InstallerValues) -> Path | None:
    """Grava a configuração e preserva uma cópia datada quando já existe."""
    config_path = values.install_directory / "config.toml"
    backup_path: Path | None = None
    if config_path.exists():
        suffix = datetime.now().strftime("%Y%m%d-%H%M%S")
        backup_path = config_path.with_name(f"config.toml.backup-{suffix}")
        shutil.copy2(config_path, backup_path)
    config_path.write_text(build_config(values), encoding="utf-8")
    return backup_path


def store_mysql_password(password: str) -> None:
    """Salva a senha na variável de usuário já adotada pela aplicação."""
    if not password:
        return
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, "Environment") as key:
        winreg.SetValueEx(key, MYSQL_PASSWORD_ENV, 0, winreg.REG_SZ, password)
    os.environ[MYSQL_PASSWORD_ENV] = password
    # Notifica aplicações futuras de que o ambiente persistente foi alterado.
    result = ctypes.c_ulong()
    ctypes.windll.user32.SendMessageTimeoutW(
        0xFFFF,
        0x001A,
        0,
        "Environment",
        0x0002,
        5000,
        ctypes.byref(result),
    )


def run_doctor(values: InstallerValues) -> tuple[int, str]:
    """Executa a validação local usando exatamente o binário recém-instalado."""
    executable = values.install_directory / "dist" / "taxlink-nfse.exe"
    config = values.install_directory / "config.toml"
    completed = subprocess.run(
        [str(executable), "--config", str(config), "doctor"],
        cwd=values.install_directory,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    output = "\n".join(
        part.strip() for part in (completed.stdout, completed.stderr) if part.strip()
    )
    return completed.returncode, output


def doctor_failed_only_mysql(output: str) -> bool:
    """Indica se todas as falhas do diagnóstico pertencem ao destino MySQL."""
    failures = [line for line in output.splitlines() if line.startswith("FALHA ")]
    return bool(failures) and all("mysql" in line.lower() for line in failures)


def register_daily_task(values: InstallerValues) -> tuple[int, str]:
    """Abre a solicitação segura da credencial e registra a tarefa diária."""
    script = values.install_directory / "scripts" / "install-task.ps1"
    command = [
        "powershell.exe",
        "-NoProfile",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
        str(script),
        "-DailyAt",
        values.daily_at,
        "-LogonType",
        "Password",
        "-Force",
    ]
    creation_flags = getattr(subprocess, "CREATE_NEW_CONSOLE", 0)
    completed = subprocess.run(
        command,
        cwd=values.install_directory,
        timeout=300,
        check=False,
        creationflags=creation_flags,
    )
    if completed.returncode == 0:
        return 0, f"Tarefa '{TASK_NAME}' registrada para {values.daily_at}."
    return completed.returncode, (
        "Não foi possível registrar a tarefa. Execute depois "
        f"{script} como administrador."
    )


def append_install_log(destination: Path, lines: list[str]) -> None:
    """Registra somente resultados operacionais, nunca credenciais."""
    log_directory = destination / "logs"
    log_directory.mkdir(parents=True, exist_ok=True)
    log_path = log_directory / "installer.log"
    timestamp = datetime.now().astimezone().isoformat(timespec="seconds")
    with log_path.open("a", encoding="utf-8") as log_file:
        log_file.write(f"[{timestamp}]\n")
        for line in lines:
            log_file.write(f"{line}\n")


def self_test() -> int:
    """Valida o conteúdo e uma instalação temporária sem alterar o Windows."""
    payload_root = _payload_root()
    missing = [str(path) for path in PAYLOAD_FILES if not (payload_root / path).is_file()]
    application = payload_root / "dist" / "taxlink-nfse.exe"
    application_result = subprocess.run(
        [str(application), "--help"],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    install_exit = 1
    install_error = ""
    try:
        with tempfile.TemporaryDirectory(prefix="txlink-setup-test-") as temp:
            temp_root = Path(temp)
            xml_directory = temp_root / "saam-xml"
            install_directory = temp_root / "TaxLink"
            xml_directory.mkdir()
            values = validate_values(
                {
                    "install_directory": install_directory,
                    "xml_directory": xml_directory,
                    "daily_at": "02:00",
                    "install_task": False,
                    "mysql_enabled": False,
                    "mysql_host": "127.0.0.1",
                    "mysql_port": "3306",
                    "mysql_database": "work7078_cont_app",
                    "mysql_username": "taxlink",
                    "mysql_password": "",
                    "mysql_table": "nf_importada",
                    "unit_code": "TESTE",
                    "system_unit_id": "1",
                    "unit_tax_id": "05.029.600/0003-68",
                    "unit_name": "Unidade de teste",
                }
            )
            install_directory.mkdir(parents=True)
            (install_directory / "data").mkdir()
            (install_directory / "logs").mkdir()
            copy_payload(install_directory)
            write_config(values)
            install_exit, install_error = run_doctor(values)
    except Exception as exc:
        install_error = str(exc)
    result = {
        "missing_payload": missing,
        "application_exit": application_result.returncode,
        "application_help": "Importa XMLs NFS-e" in application_result.stdout,
        "temporary_install_exit": install_exit,
        "temporary_install_output": install_error,
    }
    print(json.dumps(result, ensure_ascii=False))
    return 0 if not missing and application_result.returncode == 0 and install_exit == 0 else 1


def ensure_administrator() -> None:
    """Solicita elevação somente para a instalação, não para o autoteste."""
    if ctypes.windll.shell32.IsUserAnAdmin():
        return
    if getattr(sys, "frozen", False):
        executable = sys.executable
        parameters = subprocess.list2cmdline(sys.argv[1:])
    else:
        executable = sys.executable
        parameters = subprocess.list2cmdline([str(Path(__file__).resolve()), *sys.argv[1:]])
    result = ctypes.windll.shell32.ShellExecuteW(
        None, "runas", executable, parameters, None, 1
    )
    if result <= 32:
        raise PermissionError("A instalação requer autorização de administrador.")
    raise SystemExit(0)


def _prompt(label: str, default: str = "") -> str:
    """Lê um valor mantendo o padrão quando o usuário apenas pressiona Enter."""
    suffix = f" [{default}]" if default else ""
    entered = input(f"{label}{suffix}: ").strip()
    return entered or default


def _prompt_yes_no(label: str, *, default: bool) -> bool:
    """Solicita uma confirmação curta e repete em caso de resposta inválida."""
    options = "S/n" if default else "s/N"
    while True:
        entered = input(f"{label} [{options}]: ").strip().lower()
        if not entered:
            return default
        if entered in {"s", "sim"}:
            return True
        if entered in {"n", "nao", "não"}:
            return False
        print("Digite S para sim ou N para não.")


def collect_values() -> InstallerValues:
    """Conduz as perguntas necessárias e devolve valores já validados."""
    print("\n1/3 - Pastas e agendamento")
    raw: dict[str, object] = {
        "install_directory": _prompt("Pasta de instalação", r"C:\TaxLink"),
        "xml_directory": _prompt(
            "Diretório dos XMLs do SAAM", r"C:\SAAM\XML\XML NFSE"
        ),
        "daily_at": _prompt("Horário diário (HH:mm)", "02:00"),
        "install_task": _prompt_yes_no("Registrar a tarefa diária?", default=True),
    }
    pdf_enabled = _prompt_yes_no("Habilitar o roteamento de PDFs?", default=False)
    raw["pdf_enabled"] = pdf_enabled
    if pdf_enabled:
        raw["pdf_source_directory"] = _prompt(
            "Diretório dos PDFs do SAAM", r"C:\SAAM\PDF"
        )
        raw["pdf_destination_root"] = _prompt(
            "Raiz AGIR para destino dos PDFs", r"X:\AGIR"
        )
    else:
        raw["pdf_source_directory"] = r"C:\SAAM\PDF"
        raw["pdf_destination_root"] = r"X:\AGIR"

    print("\n2/3 - MySQL")
    mysql_enabled = _prompt_yes_no("Habilitar o envio ao MySQL?", default=False)
    raw["mysql_enabled"] = mysql_enabled
    if mysql_enabled:
        raw["mysql_host"] = _prompt("Host", "127.0.0.1")
        raw["mysql_port"] = _prompt("Porta", "3306")
        raw["mysql_database"] = _prompt("Banco", "work7078_cont_app")
        raw["mysql_username"] = _prompt("Usuário", "taxlink")
        raw["mysql_table"] = _prompt("Tabela", "nf_importada")
        raw["mysql_password"] = getpass.getpass(
            "Senha MySQL (não será exibida): "
        )
    else:
        raw.update(
            mysql_host="127.0.0.1",
            mysql_port="3306",
            mysql_database="work7078_cont_app",
            mysql_username="taxlink",
            mysql_table="nf_importada",
            mysql_password="",
        )

    print("\n3/3 - Unidade")
    raw["unit_code"] = _prompt("Código da unidade", "hugol")
    raw["system_unit_id"] = _prompt("system_unit_id legado (opcional)", "")
    raw["start_year"] = _prompt("Ano inicial dos XMLs", str(datetime.now().year))
    raw["unit_tax_id"] = _prompt("CNPJ da unidade", "05.029.600/0003-68")
    raw["unit_name"] = _prompt("Nome da unidade", "HUGOL")
    if pdf_enabled:
        raw["pdf_source_aliases"] = _prompt(
            "Aliases da pasta PDF (separados por vírgula)", "HUGOL"
        )
        raw["pdf_destination_folder"] = _prompt(
            "Nome completo da pasta da empresa",
            "AGIR 03 - HUGOL 05.029.600 0003-68 - 333",
        )
    else:
        raw["pdf_source_aliases"] = ""
        raw["pdf_destination_folder"] = ""
    return validate_values(raw)


def perform_install(values: InstallerValues) -> tuple[str, str, bool]:
    """Copia, configura, diagnostica e opcionalmente agenda a aplicação."""
    log_lines: list[str] = []
    try:
        values.install_directory.mkdir(parents=True, exist_ok=True)
        (values.install_directory / "data").mkdir(exist_ok=True)
        (values.install_directory / "logs").mkdir(exist_ok=True)
        copy_payload(values.install_directory)
        backup = write_config(values)
        if backup:
            log_lines.append(f"Configuração anterior preservada em {backup.name}.")
        if values.mysql_enabled:
            store_mysql_password(values.mysql_password)

        doctor_code, doctor_output = run_doctor(values)
        log_lines.append(f"Doctor retornou {doctor_code}.")
        log_lines.extend(doctor_output.splitlines())
        mysql_warning = bool(
            doctor_code != 0
            and values.mysql_enabled
            and doctor_failed_only_mysql(doctor_output)
        )
        if doctor_code != 0 and not mysql_warning:
            raise RuntimeError(
                "A aplicação foi copiada, mas a validação falhou:\n\n" + doctor_output
            )
        if mysql_warning:
            warning = (
                "AVISO: MySQL indisponível. A tarefa será instalada mesmo assim; "
                "os XMLs continuarão sendo gravados no SQLite e ficarão pendentes "
                "para envio posterior."
            )
            log_lines.append(warning)
            doctor_output = f"{doctor_output}\n{warning}"

        task_message = "Tarefa diária não solicitada."
        if values.install_task:
            print(
                "\nO Windows abrirá uma solicitação para a credencial da conta "
                "que executará a tarefa sem sessão aberta."
            )
            task_code, task_message = register_daily_task(values)
            log_lines.append(task_message)
            if task_code != 0:
                raise RuntimeError(task_message)

        append_install_log(values.install_directory, log_lines)
        return task_message, doctor_output, mysql_warning
    except Exception as exc:
        log_lines.append(f"ERRO: {exc}")
        try:
            append_install_log(values.install_directory, log_lines)
        except Exception:
            pass
        raise


def print_summary(values: InstallerValues) -> None:
    """Mostra o que será aplicado sem revelar a senha do banco."""
    mysql_destination = (
        f"{values.mysql_host}:{values.mysql_port}/{values.mysql_database}"
        if values.mysql_enabled
        else "desabilitado"
    )
    task = f"diária às {values.daily_at}" if values.install_task else "não registrar"
    pdf_destination = (
        f"{values.pdf_source_directory} -> {values.pdf_destination_root}"
        if values.pdf_enabled
        else "desabilitado"
    )
    print("\nResumo:")
    print(f"  Instalação: {values.install_directory}")
    print(f"  XMLs do SAAM: {values.xml_directory}")
    print(f"  Tarefa: {task}")
    print(f"  PDFs: {pdf_destination}")
    print(f"  MySQL: {mysql_destination}")
    legacy_id = values.system_unit_id if values.system_unit_id is not None else "não usado"
    print(
        f"  Unidade: {values.unit_code} / ID legado {legacy_id} / "
        f"CNPJ {values.unit_tax_id} / início {values.start_year}"
    )


def main() -> None:
    """Inicia o assistente de instalação executável pelo duplo clique."""
    if "--self-test" in sys.argv:
        raise SystemExit(self_test())
    ensure_administrator()
    try:
        print("=" * 64)
        print(f"TxLink NFS-e {APP_VERSION} - Assistente de instalação")
        print("=" * 64)
        print("Git e Python não são necessários nesta máquina.")
        while True:
            try:
                values = collect_values()
                break
            except ValueError as exc:
                print(f"\nConfiguração inválida: {exc}")
                if not _prompt_yes_no("Tentar preencher novamente?", default=True):
                    print("Instalação cancelada.")
                    return

        config_path = values.install_directory / "config.toml"
        if config_path.exists() and not _prompt_yes_no(
            "Já existe um config.toml. Criar backup e substituí-lo?", default=False
        ):
            print("Instalação cancelada; nenhum arquivo de configuração foi alterado.")
            return
        print_summary(values)
        if not _prompt_yes_no("Confirmar a instalação com esses dados?", default=True):
            print("Instalação cancelada.")
            return

        print("\nCopiando e validando a aplicação...")
        task_message, doctor_output, mysql_warning = perform_install(values)
        conclusion = "INSTALAÇÃO CONCLUÍDA COM AVISO" if mysql_warning else "INSTALAÇÃO CONCLUÍDA"
        print(f"\n{conclusion}")
        print(f"Pasta: {values.install_directory}")
        print(task_message)
        print("\nValidação:")
        print(doctor_output)
    except (KeyboardInterrupt, EOFError):
        print("\nInstalação cancelada.")
    except Exception as exc:
        print("\nFALHA NA INSTALAÇÃO")
        print(exc)
        print("\nDetalhes técnicos:")
        print(traceback.format_exc(limit=3))
    finally:
        try:
            input("\nPressione Enter para fechar...")
        except (EOFError, KeyboardInterrupt):
            pass


if __name__ == "__main__":
    main()
