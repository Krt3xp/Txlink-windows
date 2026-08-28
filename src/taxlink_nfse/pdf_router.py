"""Extração e roteamento dos PDFs de NFS-e produzidos pelo SAAM.

O roteador move cada arquivo para seu destino oficial e recusa sobrescrever um
destino com conteúdo diferente. Se a movimentação falhar, o PDF permanece na
origem para uma tentativa posterior.
"""

from __future__ import annotations

import hashlib
import logging
import re
import shutil
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path

from pypdf import PdfReader

from taxlink_nfse.config import PdfRouterConfig, UnitConfig, normalize_tax_id


TARGET_DIRECTORY = "02.01. SERVICOS CONTRATADOS"


class PdfReadError(ValueError):
    """Indica que o conteúdo textual necessário não pôde ser lido do PDF."""


class PdfRoutingError(ValueError):
    """Indica que um PDF identificado não pode ser roteado com segurança."""


class PdfProcessingError(RuntimeError):
    """Acrescenta a etapa operacional sem ocultar a causa original da falha."""

    def __init__(self, stage: str, cause: Exception):
        super().__init__(str(cause))
        self.stage = stage


@dataclass(frozen=True, slots=True)
class PdfDocumentData:
    """Campos do PDF usados para auditoria e composição da competência."""

    issued_on: date
    company_name: str


@dataclass(slots=True)
class PdfRouteResult:
    """Contadores e erros produzidos por uma varredura do diretório de PDFs."""

    enabled: bool
    directory: str
    directory_available: bool = True
    scanned: int = 0
    moved: int = 0
    ignored: int = 0
    failed: int = 0
    errors: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, object]:
        """Retorna uma estrutura simples para o JSON emitido pela CLI."""
        return {
            "enabled": self.enabled,
            "directory": self.directory,
            "directory_available": self.directory_available,
            "scanned": self.scanned,
            "moved": self.moved,
            "ignored": self.ignored,
            "failed": self.failed,
            "errors": self.errors,
        }


class PdfTextExtractor:
    """Extrai texto de PDFs digitais sem modificar o documento original."""

    def read_text(self, path: Path) -> str:
        """Lê todas as páginas e rejeita PDFs corrompidos, protegidos ou sem texto."""
        try:
            reader = PdfReader(path)
            if reader.is_encrypted and reader.decrypt("") == 0:
                raise PdfReadError("PDF protegido por senha.")
            text = "\n".join((page.extract_text() or "") for page in reader.pages)
        except PdfReadError:
            raise
        except Exception as exc:
            raise PdfReadError(f"Não foi possível ler o PDF: {exc}") from exc
        if not text.strip():
            raise PdfReadError(
                "PDF sem texto pesquisável; documentos digitalizados exigem OCR."
            )
        return text


class PdfInvoiceRouter:
    """Identifica a unidade pela pasta, extrai a competência e move o PDF."""

    def __init__(
        self,
        config: PdfRouterConfig,
        units: tuple[UnitConfig, ...],
        extractor: PdfTextExtractor | None = None,
    ):
        """Recebe configuração e extrator substituível para manter testes isolados."""
        self.config = config
        self.units = tuple(
            unit
            for unit in units
            if unit.pdf_enabled and unit.pdf_destination_path is not None
        )
        self.disabled_pdf_units = tuple(unit for unit in units if not unit.pdf_enabled)
        self.extractor = extractor or PdfTextExtractor()
        self.logger = logging.getLogger(__name__)

    def route_all(self) -> PdfRouteResult:
        """Processa todos os PDFs e continua a varredura após falhas individuais."""
        source = self.config.source_directory
        result = PdfRouteResult(enabled=self.config.enabled, directory=str(source))
        if not self.config.enabled:
            return result
        if not source.is_dir():
            result.directory_available = False
            result.failed = 1
            message = f"Diretório de PDF indisponível: {source}"
            result.errors.append(message)
            self.logger.error(message)
            return result

        try:
            candidates = source.rglob("*") if self.config.recursive else source.iterdir()
            paths = sorted(
                path
                for path in candidates
                if path.is_file() and path.suffix.lower() == ".pdf"
            )
        except OSError as exc:
            result.failed = 1
            message = f"Falha ao listar o diretório de PDFs {source}: {exc}"
            result.errors.append(message)
            self.logger.error(message)
            return result
        for path in paths:
            result.scanned += 1
            try:
                outcome = self._route_one(path)
                if outcome == "moved":
                    result.moved += 1
                else:
                    # Uma unidade desabilitada ou não mapeada não é erro
                    # operacional; o PDF permanece intocado na origem.
                    result.ignored += 1
            except PdfProcessingError as exc:
                result.failed += 1
                message = f"arquivo={path} etapa={exc.stage} erro={exc}"
                result.errors.append(message)
                self.logger.error("status=ERRO %s", message)
            except Exception as exc:
                result.failed += 1
                message = f"arquivo={path} etapa=processamento erro={exc}"
                result.errors.append(message)
                self.logger.error("status=ERRO %s", message)
        return result

    def _route_one(self, source_path: Path) -> str:
        """Roteia um arquivo usando exclusivamente o CNPJ da primeira pasta."""
        try:
            unit = self._unit_from_first_directory(source_path)
        except Exception as exc:
            raise PdfProcessingError("identificacao_unidade", exc) from exc
        disabled_unit = self._disabled_unit_from_first_directory(source_path)
        if unit is None and disabled_unit is not None:
            self.logger.info(
                "[%s] PDF ignorado: %s | motivo=roteamento de PDF desabilitado "
                "para a empresa",
                disabled_unit.tax_id,
                source_path,
            )
            return "ignored"

        if unit is None:
            relative = source_path.relative_to(self.config.source_directory)
            folder_identifier = (
                relative.parts[0] if len(relative.parts) >= 2 else "ausente"
            )
            self.logger.info(
                "[%s] PDF ignorado: %s | motivo=CNPJ da primeira pasta não "
                "corresponde a nenhuma empresa configurada",
                folder_identifier,
                source_path,
            )
            return "ignored"

        try:
            text = self.extractor.read_text(source_path)
        except Exception as exc:
            raise PdfProcessingError("leitura_pdf", exc) from exc

        try:
            document = PdfDocumentData(
                issued_on=extract_emission_date(text),
                company_name=extract_company_name(text),
            )
        except Exception as exc:
            raise PdfProcessingError("extracao_data_emissao", exc) from exc
        destination = self.destination_for(unit, document.issued_on, source_path.name)
        try:
            created_directories = _prepare_destination_directory(destination)
            for created_directory in created_directories:
                self.logger.info(
                    "[%s] Pasta criada com sucesso: %s",
                    unit.tax_id,
                    created_directory,
                )
            if destination.exists():
                if _same_file_content(source_path, destination):
                    source_path.unlink()
                    self._log_success_paths(
                        unit,
                        source_path,
                        destination,
                        document,
                        reason="destino_identico_origem_removida",
                    )
                    return "moved"
                raise PdfRoutingError(
                    f"Destino já existe com conteúdo diferente: {destination}"
                )
            shutil.move(source_path, destination)
        except Exception as exc:
            raise PdfProcessingError("movimentacao_destino", exc) from exc
        self._log_success_paths(unit, source_path, destination, document)
        return "moved"

    def _log_success_paths(
        self,
        unit: UnitConfig,
        source_path: Path,
        destination: Path,
        document: PdfDocumentData,
        reason: str | None = None,
    ) -> None:
        """Registra origem e destino em linhas separadas, ambas identificadas pelo CNPJ."""
        self.logger.info("[%s] Origem do PDF: %s", unit.tax_id, source_path)
        details = (
            f"status=SUCESSO razao_social="
            f"{document.company_name or 'não identificada'} "
            f"data_emissao={document.issued_on.isoformat()}"
        )
        if reason:
            details += f" motivo={reason}"
        self.logger.info(
            "[%s] Destino do PDF: %s | %s",
            unit.tax_id,
            destination,
            details,
        )

    def _unit_from_first_directory(self, path: Path) -> UnitConfig | None:
        """Usa somente a primeira pasta relativa à origem, conforme a regra do SAAM."""
        relative = path.relative_to(self.config.source_directory)
        if len(relative.parts) < 2:
            return None
        identifier = relative.parts[0]
        matches = [unit for unit in self.units if _unit_matches_tax_id(unit, identifier)]
        if len(matches) > 1:
            raise PdfRoutingError(
                f"Primeira pasta identifica mais de uma unidade: {identifier}"
            )
        return matches[0] if matches else None

    def _disabled_unit_from_first_directory(self, path: Path) -> UnitConfig | None:
        """Retorna a unidade cuja árvore está com o roteamento de PDF desabilitado."""
        relative = path.relative_to(self.config.source_directory)
        if len(relative.parts) < 2:
            return None
        identifier = relative.parts[0]
        return next(
            (
                unit
                for unit in self.disabled_pdf_units
                if _unit_matches_tax_id(unit, identifier)
            ),
            None,
        )

    def destination_for(self, unit: UnitConfig, issued_on: date, filename: str) -> Path:
        """Resolve ``YYYY`` e ``MM`` no modelo de destino da unidade."""
        template = unit.pdf_destination_path
        if template is None:
            raise PdfRoutingError(
                f"Unidade {unit.tax_id} não possui pdf_destination_path."
            )
        current = Path(template.anchor)
        for component in template.parts[1:]:
            if component == "YYYY":
                current = _matching_period_directory(
                    current,
                    rf"(?<!\d){issued_on.year:04d}(?!\d)",
                    f"Ano {issued_on.year:04d}",
                    "ano",
                )
            elif component == "MM":
                current = _matching_period_directory(
                    current,
                    rf"(?<!\d){issued_on.month:02d}(?!\d)",
                    f"{issued_on.month:02d}",
                    "mês",
                )
            else:
                current /= component
        return current / filename


_EMISSION_PATTERN = re.compile(
    r"(?:data(?:\s*(?:e|/)\s*hora)?\s+(?:da|de)\s+emiss[aã]o"
    r"(?:\s+(?:da\s+NFS-?e|do\s+documento(?:\s+fiscal)?))?|"
    r"emiss[aã]o)\s*[:\-]?\s*"
    r"(?P<date>\d{2}[./-]\d{2}[./-]\d{4}|\d{4}-\d{2}-\d{2})",
    re.IGNORECASE,
)
_COMPANY_PATTERN = re.compile(
    r"(?:raz[aã]o\s+social|nome\s*/\s*raz[aã]o\s+social|"
    r"nome\s*/\s*nome\s+empresarial|nome\s+empresarial)"
    r"\s*:?\s*(?P<value>.*)$",
    re.IGNORECASE,
)


def extract_emission_date(text: str) -> date:
    """Extrai apenas uma data explicitamente rotulada como emissão."""
    match = _EMISSION_PATTERN.search(text)
    if match is None:
        raise PdfReadError("Data de emissão não encontrada no PDF.")
    raw_date = match.group("date")
    for date_format in ("%d/%m/%Y", "%d-%m-%Y", "%d.%m.%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(raw_date, date_format).date()
        except ValueError:
            continue
    raise PdfReadError(f"Data de emissão inválida: {raw_date}")


def extract_company_name(text: str) -> str:
    """Extrai a razão social para conferência no log, sem usá-la como chave fiscal."""
    lines = [line.strip() for line in text.splitlines()]
    for index, line in enumerate(lines):
        match = _COMPANY_PATTERN.search(line)
        if match is None:
            continue
        value = match.group("value").strip(" :-")
        if value:
            return value
        for following in lines[index + 1 :]:
            if following:
                return following.strip()
    return ""


def _unit_matches_tax_id(unit: UnitConfig, identifier: str) -> bool:
    """Compara a primeira pasta da origem com o CNPJ configurado da unidade."""
    folder_tax_id = normalize_tax_id(identifier)
    return (
        folder_tax_id.isdigit()
        and len(folder_tax_id) == 14
        and folder_tax_id == normalize_tax_id(unit.tax_id)
    )


def _matching_period_directory(
    parent: Path,
    pattern: str,
    canonical_name: str,
    period_label: str,
) -> Path:
    """Reutiliza uma pasta direta que contenha o ano ou mês como número isolado."""
    if not parent.is_dir():
        return parent / canonical_name
    try:
        matches = sorted(
            child
            for child in parent.iterdir()
            if child.is_dir() and re.search(pattern, child.name)
        )
    except OSError as exc:
        raise PdfRoutingError(f"Não foi possível listar {parent}: {exc}") from exc
    if len(matches) > 1:
        raise PdfRoutingError(
            f"Mais de uma pasta representa o {period_label}: "
            + ", ".join(str(path) for path in matches)
        )
    return matches[0] if matches else parent / canonical_name


def _same_file_content(left: Path, right: Path) -> bool:
    """Evita recalcular hashes quando os tamanhos já demonstram diferença."""
    if left.stat().st_size != right.stat().st_size:
        return False
    return _sha256(left) == _sha256(right)


def _prepare_destination_directory(destination: Path) -> tuple[Path, ...]:
    """Autoriza a movimentação somente na pasta final contábil definida pelo projeto.

    A primeira verificação ocorre antes de criar diretórios. A segunda usa o
    caminho real depois da criação e também bloqueia junctions ou links que
    redirecionem a pasta fixa para um diretório com outro nome. O retorno contém
    somente os diretórios que não existiam antes desta operação.
    """
    target_directory = destination.parent
    if target_directory.name != TARGET_DIRECTORY:
        raise PdfRoutingError(
            "Movimentação bloqueada: a pasta final deve ser exatamente "
            f"'{TARGET_DIRECTORY}', recebido '{target_directory.name}'."
        )
    missing_directories: list[Path] = []
    current = target_directory
    while not current.exists():
        missing_directories.append(current)
        parent = current.parent
        if parent == current:
            break
        current = parent
    target_directory.mkdir(parents=True, exist_ok=True)
    resolved_directory = target_directory.resolve(strict=True)
    if resolved_directory.name != TARGET_DIRECTORY:
        raise PdfRoutingError(
            "Movimentação bloqueada: o caminho real da pasta final não termina em "
            f"'{TARGET_DIRECTORY}': {resolved_directory}"
        )
    return tuple(reversed(missing_directories))


def _sha256(path: Path) -> str:
    """Calcula o hash em blocos para não carregar PDFs grandes na memória."""
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()
