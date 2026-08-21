"""Testes da extração e do roteamento de notas fiscais em PDF."""

from __future__ import annotations

import tempfile
import unittest
from datetime import date
from pathlib import Path

from taxlink_nfse.config import PdfRoutingConfig, UnitConfig
from taxlink_nfse.pdf_router import (
    ParsedPdfInvoice,
    PdfDependencyError,
    PdfDirectoryRouter,
    PdfInvoiceParser,
    PdfParseError,
)


class PdfParserTests(unittest.TestCase):
    def test_extracts_configured_recipient_and_issue_date(self) -> None:
        text = """
PRESTADOR DE SERVICOS
Razao Social: FORNECEDOR EXEMPLO LTDA
CNPJ: 28.524.508/0001-08
TOMADOR DE SERVICOS
Razao Social: ASSOCIACAO DE GESTAO, INOVACAO E RESULTADOS EM SAUDE
CNPJ: 05.029.600/0003-68
Data de Emissao: 15/01/2026 10:32
"""

        document = PdfInvoiceParser().parse_text(text, "05029600000368")

        self.assertEqual(document.unit_tax_id, "05029600000368")
        self.assertEqual(
            document.legal_name,
            "ASSOCIACAO DE GESTAO, INOVACAO E RESULTADOS EM SAUDE",
        )
        self.assertEqual(document.issue_date, date(2026, 1, 15))

    def test_accepts_national_nfse_emission_label(self) -> None:
        document = PdfInvoiceParser().parse_text(
            """Tomador de Servicos
RazaoSocial: Unidade Teste
CNPJ 05.029.600/0003-68
Data e Hora de Emissao da NFS-e:
2026-08-21 09:30:00""",
            "05029600000368",
        )

        self.assertEqual(document.issue_date, date(2026, 8, 21))

    def test_uses_folder_cnpj_when_taker_cnpj_is_absent(self) -> None:
        text = (
            "Razao Social: FORNECEDOR LTDA CNPJ 28.524.508/0001-08 "
            "Tomador Razao Social: UNIDADE CORRETA CNPJ: "
            "Data de Emissao 15/01/2026"
        )

        document = PdfInvoiceParser().parse_text(text, "05029600000368")

        self.assertEqual(document.unit_tax_id, "05029600000368")
        self.assertEqual(document.legal_name, "UNIDADE CORRETA")

    def test_rejects_text_without_required_fields(self) -> None:
        with self.assertRaisesRegex(PdfParseError, "Data de emissao"):
            PdfInvoiceParser().parse_text(
                "Tomador CNPJ 05.029.600/0003-68\nRazao Social: Unidade Teste",
                "05029600000368",
            )


class PdfRouterTests(unittest.TestCase):
    def _config(self, root: Path, strategy: str = "rename") -> PdfRoutingConfig:
        return PdfRoutingConfig(
            enabled=True,
            source_directory=root / "sam",
            destination_root=root / "destino",
            errors_directory=root / "sam" / "erros",
            recursive=True,
            duplicate_strategy=strategy,
            target_subdirectory="02.01. SERVICOS CONTRATADOS",
        )

    def _unit(self) -> UnitConfig:
        return UnitConfig(
            code="hugol",
            tax_id="05029600000368",
            name="ASSOCIACAO DE GESTAO, INOVACAO E RESULTADOS EM SAUDE",
            enabled=True,
            start_year=2026,
            destination_name="AGIR 03 - HUGOL 05.029.600 0003-68 - 333",
        )

    @staticmethod
    def _source_pdf(
        config: PdfRoutingConfig,
        name: str,
        unit_directory: str = "0502960000368",
    ) -> Path:
        source = (
            config.source_directory
            / unit_directory
            / "2026"
            / "Agosto"
            / name
        )
        source.parent.mkdir(parents=True, exist_ok=True)
        return source

    def test_copies_to_company_year_and_month_and_skips_identical(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            config = self._config(root)
            config.destination_root.mkdir()
            source = self._source_pdf(config, "nota.PDF")
            source.write_bytes(b"pdf de teste")

            class KnownParser:
                def parse_file(self, path: Path, unit_tax_id: str):
                    if unit_tax_id != "05029600000368":
                        raise AssertionError("Unidade nao veio da pasta SAAM")
                    return ParsedPdfInvoice(
                        unit_tax_id,
                        "ASSOCIACAO DE GESTAO, INOVACAO E RESULTADOS EM SAUDE",
                        date(2026, 1, 15),
                    )

            router = PdfDirectoryRouter(config, (self._unit(),), parser=KnownParser())
            first = router.route_all()
            second = router.route_all()
            expected = (
                config.destination_root
                / "AGIR"
                / "Ano 2026"
                / "Empresas"
                / self._unit().destination_name
                / "01"
                / "02.01. SERVICOS CONTRATADOS"
                / "nota.PDF"
            )

            self.assertEqual(first.copied, 1)
            self.assertEqual(second.duplicates, 1)
            self.assertEqual(expected.read_bytes(), b"pdf de teste")

    def test_moves_unknown_cnpj_to_error_directory(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            config = self._config(root)
            source = self._source_pdf(
                config, "desconhecida.pdf", unit_directory="99999999999999"
            )
            source.write_bytes(b"pdf")

            class UnknownParser:
                def parse_file(self, path: Path, unit_tax_id: str):
                    raise AssertionError("PDF de pasta desconhecida nao deve ser aberto")

            result = PdfDirectoryRouter(
                config, (self._unit(),), parser=UnknownParser()
            ).route_all()

            self.assertEqual(result.unknown_tax_id, 1)
            self.assertEqual(result.failed, 1)
            self.assertFalse(source.exists())
            self.assertTrue(
                (config.errors_directory / "cnpj_desconhecido" / source.name).is_file()
            )

    def test_moves_invalid_pdf_to_error_directory(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            config = self._config(root)
            source = self._source_pdf(config, "invalida.pdf")
            source.write_bytes(b"nao e pdf")

            class InvalidParser:
                def parse_file(self, path: Path, unit_tax_id: str):
                    raise PdfParseError("PDF invalido")

            result = PdfDirectoryRouter(
                config, (self._unit(),), parser=InvalidParser()
            ).route_all()

            self.assertEqual(result.invalid_pdf, 1)
            self.assertEqual(result.failed, 1)
            self.assertTrue(
                (config.errors_directory / "pdf_invalido" / source.name).is_file()
            )

    def test_installation_failure_does_not_move_source_pdf(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            config = self._config(root)
            source = self._source_pdf(config, "nota.pdf")
            source.write_bytes(b"pdf")

            class MissingDependencyParser:
                def parse_file(self, path: Path, unit_tax_id: str):
                    raise PdfDependencyError("pypdf ausente")

            with self.assertRaises(PdfDependencyError):
                PdfDirectoryRouter(
                    config, (self._unit(),), parser=MissingDependencyParser()
                ).route_all()

            self.assertTrue(source.is_file())
            self.assertFalse(config.errors_directory.exists())


if __name__ == "__main__":
    unittest.main()
