"""Extração e roteamento de notas fiscais em PDF vindas do diretório SAM."""

from __future__ import annotations

import filecmp
import logging
import re
import shutil
import unicodedata
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Callable

from taxlink_nfse.config import PdfRoutingConfig, UnitConfig, normalize_tax_id


class PdfParseError(ValueError):
    """Indica que um PDF não pôde ser lido ou não contém os campos obrigatórios."""


class PdfDependencyError(RuntimeError):
    """Indica instalação incompleta; o arquivo de origem deve permanecer intacto."""


@dataclass(frozen=True, slots=True)
class ParsedPdfInvoice:
    """Campos mínimos usados para conferir e rotear uma nota fiscal."""

    unit_tax_id: str
    legal_name: str
    issue_date: date


@dataclass(slots=True)
class PdfRoutingResult:
    """Contadores de uma varredura de PDFs."""

    directory: str
    enabled: bool = True
    directory_available: bool = True
    scanned: int = 0
    copied: int = 0
    duplicates: int = 0
    unknown_tax_id: int = 0
    invalid_pdf: int = 0
    failed: int = 0
    errors: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, object]:
        return {
            "directory": self.directory,
            "enabled": self.enabled,
            "directory_available": self.directory_available,
            "scanned": self.scanned,
            "copied": self.copied,
            "duplicates": self.duplicates,
            "unknown_tax_id": self.unknown_tax_id,
            "invalid_pdf": self.invalid_pdf,
            "failed": self.failed,
            "errors": self.errors,
        }


class PdfInvoiceParser:
    """Extrai com pypdf a razão social do tomador e a data de emissão."""

    _cnpj_pattern = re.compile(
        r"(?<!\d)(\d{2}\s*[.]?\s*\d{3}\s*[.]?\s*\d{3}"
        r"\s*[/]?\s*\d{4}\s*[-]?\s*\d{2})(?!\d)"
    )
    _date_pattern = re.compile(
        r"(?:data\s+(?:e\s+hora\s+)?d[ae]\s+emiss[aã]o|"
        r"emiss[aã]o|emitid[ao]\s+em)"
        r"[^\d]{0,40}(\d{2}[/.\-]\d{2}[/.\-]\d{4}|"
        r"\d{4}[/.\-]\d{2}[/.\-]\d{2})",
        re.IGNORECASE,
    )
    _legal_name_pattern = re.compile(
        r"(?:nome\s*/?\s*)?raz[aã]o\s*social|nome\s*empresarial",
        re.IGNORECASE,
    )

    def __init__(self, text_extractor: Callable[[Path], str] | None = None):
        self.text_extractor = text_extractor or self._extract_pdf_text

    def parse_file(
        self, path: Path, unit_tax_id: str
    ) -> ParsedPdfInvoice:
        try:
            text = self.text_extractor(path)
        except PdfDependencyError:
            raise
        except PdfParseError:
            raise
        except Exception as exc:
            raise PdfParseError(f"Nao foi possivel ler o PDF: {exc}") from exc
        return self.parse_text(text, unit_tax_id)

    def parse_text(
        self, text: str, unit_tax_id: str
    ) -> ParsedPdfInvoice:
        """Extrai conferência e emissão; a unidade já vem da pasta do SAAM."""
        normalized_text = "\n".join(
            " ".join(line.split())
            for line in unicodedata.normalize("NFKC", str(text or "")).splitlines()
        ).strip()
        if not normalized_text:
            raise PdfParseError("PDF sem texto extraivel.")

        unit_tax_id = normalize_tax_id(unit_tax_id)
        if not unit_tax_id:
            raise PdfParseError("CNPJ da pasta de origem nao informado.")

        issue_date = self._extract_issue_date(normalized_text)
        if issue_date is None:
            raise PdfParseError("Data de emissao nao encontrada ou invalida.")
        legal_name = self._extract_taker_legal_name(normalized_text)
        if not legal_name:
            raise PdfParseError("Razao social do tomador/destinatario nao encontrada.")
        return ParsedPdfInvoice(unit_tax_id, legal_name, issue_date)

    def _extract_taker_legal_name(self, text: str) -> str:
        """Lê o nome na seção do tomador, mesmo quando seu CNPJ está vazio."""
        section_start = re.search(r"\b(?:TOMADOR|DESTINAT)", text, re.IGNORECASE)
        if not section_start:
            return ""
        section = text[section_start.end() : section_start.end() + 1800]
        section_end = re.search(
            r"\n(?:INTERMEDI|SERVI[ÇC�]O\s+PRESTADO|TRIBUTA[ÇC�][AÃ]O)",
            section,
            re.IGNORECASE,
        )
        if section_end:
            section = section[: section_end.start()]

        for label in self._legal_name_pattern.finditer(section):
            tail = section[label.end() : label.end() + 220].lstrip(" \t\r\n:-/")
            value = re.split(
                r"\n|\s+(?:CNPJ|CPF|Inscri[cç][aã]o|Endere[cç]o|Data\b|"
                r"(?:Nome\s*/?\s*)?Raz[aã]o\s*Social\b)",
                tail,
                maxsplit=1,
                flags=re.IGNORECASE,
            )[0].strip(" :-")
            if 2 <= len(value) <= 180 and not self._cnpj_pattern.fullmatch(value):
                return value
        return ""

    def _extract_issue_date(self, text: str) -> date | None:
        match = self._date_pattern.search(text)
        if not match:
            return None
        value = match.group(1).replace(".", "/").replace("-", "/")
        formats = ("%d/%m/%Y", "%Y/%m/%d")
        for date_format in formats:
            try:
                return datetime.strptime(value, date_format).date()
            except ValueError:
                continue
        return None

    @staticmethod
    def _extract_pdf_text(path: Path) -> str:
        try:
            from pypdf import PdfReader
        except ImportError as exc:
            raise PdfDependencyError(
                "Dependencia pypdf ausente; instale requirements.txt."
            ) from exc
        try:
            reader = PdfReader(str(path), strict=False)
            if reader.is_encrypted and reader.decrypt("") == 0:
                raise PdfParseError("PDF protegido por senha.")
            return "\n".join(page.extract_text() or "" for page in reader.pages)
        except PdfParseError:
            raise
        except Exception as exc:
            raise PdfParseError(f"PDF invalido ou ilegivel: {exc}") from exc


class PdfDirectoryRouter:
    """Copia PDFs para Ano/Empresa/Mês e isola documentos com erro."""

    def __init__(
        self,
        config: PdfRoutingConfig,
        units: tuple[UnitConfig, ...],
        parser: PdfInvoiceParser | None = None,
    ):
        self.config = config
        self.units = {
            normalize_tax_id(unit.tax_id): unit for unit in units if unit.enabled
        }
        self.parser = parser or PdfInvoiceParser()
        self.logger = logging.getLogger(__name__)

    def route_all(self) -> PdfRoutingResult:
        source = self.config.source_directory
        result = PdfRoutingResult(directory=str(source), enabled=self.config.enabled)
        if not self.config.enabled:
            return result
        if not source.is_dir():
            result.directory_available = False
            self._record_failure(result, f"Diretorio de PDF indisponivel: {source}")
            return result

        for path in self._pdf_paths(source):
            result.scanned += 1
            unit = self._resolve_unit_from_path(path)
            if unit is None:
                result.unknown_tax_id += 1
                source_folder = self._source_unit_directory(path) or "?"
                self._move_to_error(
                    path,
                    "cnpj_desconhecido",
                    result,
                    f"Pasta de CNPJ nao configurada: {source_folder}",
                )
                continue
            try:
                document = self.parser.parse_file(path, unit.tax_id)
            except (OSError, PdfParseError, ValueError) as exc:
                result.invalid_pdf += 1
                self._move_to_error(path, "pdf_invalido", result, exc)
                continue

            if not _similar_company_names(document.legal_name, unit.name):
                self.logger.warning(
                    "Razao social do PDF difere da unidade configurada | arquivo=%s | "
                    "pdf=%s | config=%s | cnpj=%s",
                    path,
                    document.legal_name,
                    unit.name,
                    document.unit_tax_id,
                )

            company_directory = unit.destination_name or unit.name
            destination_directory = (
                self.config.destination_root
                / "AGIR"
                / f"Ano {document.issue_date.year:04d}"
                / "Empresas"
                / company_directory
                / f"{document.issue_date.month:02d}"
                / self.config.target_subdirectory
            )
            destination = destination_directory / path.name
            try:
                destination_directory.mkdir(parents=True, exist_ok=True)
                outcome, final_path = self._copy(path, destination)
                if outcome == "copied":
                    result.copied += 1
                    self.logger.info(
                        "PDF copiado | origem=%s | destino=%s | cnpj=%s | "
                        "razao_social=%s | emissao=%s",
                        path,
                        final_path,
                        document.unit_tax_id,
                        document.legal_name,
                        document.issue_date.isoformat(),
                    )
                else:
                    result.duplicates += 1
                    self.logger.info(
                        "PDF ja existente | origem=%s | destino=%s | "
                        "cnpj=%s | emissao=%s",
                        path,
                        final_path,
                        document.unit_tax_id,
                        document.issue_date.isoformat(),
                    )
            except OSError as exc:
                self._record_failure(
                    result, f"Falha ao copiar {path} para {destination}: {exc}"
                )
        return result

    def _pdf_paths(self, source: Path) -> list[Path]:
        iterator = source.rglob("*") if self.config.recursive else source.iterdir()
        errors = self.config.errors_directory
        return sorted(
            path
            for path in iterator
            if path.is_file()
            and path.suffix.lower() == ".pdf"
            and not _is_relative_to(path, errors)
        )

    def _resolve_unit_from_path(self, path: Path) -> UnitConfig | None:
        directory_name = self._source_unit_directory(path)
        if not directory_name:
            return None
        normalized = _normalize_saam_unit_directory(directory_name)
        unit = self.units.get(normalized)
        if unit is not None:
            return unit
        return next(
            (
                candidate
                for candidate in self.units.values()
                if candidate.code.casefold() == directory_name.casefold()
            ),
            None,
        )

    def _source_unit_directory(self, path: Path) -> str:
        try:
            parts = path.relative_to(self.config.source_directory).parts
        except ValueError:
            return ""
        return parts[0] if len(parts) >= 2 else ""

    def _copy(self, source: Path, destination: Path) -> tuple[str, Path]:
        if not destination.exists():
            shutil.copy2(source, destination)
            return "copied", destination
        if filecmp.cmp(source, destination, shallow=False):
            return "duplicate", destination
        if self.config.duplicate_strategy == "skip":
            return "duplicate", destination
        if self.config.duplicate_strategy == "overwrite":
            shutil.copy2(source, destination)
            return "copied", destination

        timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        pattern = f"{destination.stem}_*{destination.suffix}"
        for candidate in destination.parent.glob(pattern):
            if candidate.is_file() and filecmp.cmp(
                source, candidate, shallow=False
            ):
                return "duplicate", candidate
        candidate = destination.with_name(
            f"{destination.stem}_{timestamp}{destination.suffix}"
        )
        counter = 2
        while candidate.exists():
            candidate = destination.with_name(
                f"{destination.stem}_{timestamp}_{counter}{destination.suffix}"
            )
            counter += 1
        shutil.copy2(source, candidate)
        return "copied", candidate

    def _move_to_error(
        self,
        source: Path,
        category: str,
        result: PdfRoutingResult,
        reason: object,
    ) -> None:
        try:
            error_directory = self.config.errors_directory / category
            error_directory.mkdir(parents=True, exist_ok=True)
            destination = _available_path(error_directory / source.name)
            shutil.move(str(source), str(destination))
            self._record_failure(
                result,
                f"{source}: {reason}; movido para {destination}",
            )
        except OSError as exc:
            self._record_failure(
                result,
                f"{source}: {reason}; falha ao mover para erros: {exc}",
            )

    def _record_failure(self, result: PdfRoutingResult, message: str) -> None:
        result.failed += 1
        result.errors.append(message)
        self.logger.error("Falha no roteamento de PDF: %s", message)


def _available_path(path: Path) -> Path:
    if not path.exists():
        return path
    timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    candidate = path.with_name(f"{path.stem}_{timestamp}{path.suffix}")
    counter = 2
    while candidate.exists():
        candidate = path.with_name(
            f"{path.stem}_{timestamp}_{counter}{path.suffix}"
        )
        counter += 1
    return candidate


def _normalize_saam_unit_directory(value: str) -> str:
    """Normaliza CNPJ canônico ou filial SAAM com um zero omitido."""
    digits = re.sub(r"\D", "", value)
    if len(digits) == 14:
        return digits
    if 8 < len(digits) < 14:
        # Algumas árvores SAAM gravam a filial 0003 como 003. Mantemos os
        # oito dígitos da raiz e completamos filial + dígitos verificadores.
        return digits[:8] + digits[8:].zfill(6)
    return normalize_tax_id(value)


def _is_relative_to(path: Path, directory: Path) -> bool:
    try:
        path.resolve().relative_to(directory.resolve())
        return True
    except ValueError:
        return False


def _similar_company_names(left: str, right: str) -> bool:
    """Faz conferência tolerante; divergência gera aviso, nunca descarte."""

    def normalized(value: str) -> str:
        decomposed = unicodedata.normalize("NFKD", value)
        without_accents = "".join(
            character for character in decomposed
            if not unicodedata.combining(character)
        )
        return re.sub(r"[^A-Z0-9]", "", without_accents.upper())

    left_value = normalized(left)
    right_value = normalized(right)
    if not left_value or not right_value:
        return False
    return left_value in right_value or right_value in left_value
