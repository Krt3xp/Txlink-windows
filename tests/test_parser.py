"""Testes dos campos extraídos de notas, eventos e XMLs inválidos."""

from __future__ import annotations

import unittest
from decimal import Decimal

from taxlink_nfse.parser import NfseXmlParser, XmlParseError
from tests.helpers import CANCELLATION_XML, NFSE_XML


class ParserTests(unittest.TestCase):
    """Garante o contrato normalizado entregue à camada de persistência."""

    def test_parses_nfse_file_fields(self) -> None:
        """Extrai chave, fornecedor, tomador, número, valor e XML original."""
        document = NfseXmlParser().parse(NFSE_XML)

        self.assertFalse(document.is_event)
        self.assertEqual(
            document.chave_acesso,
            "330455705029600000368000000000000000000000001",
        )
        self.assertEqual(document.fornecedor, "Fornecedor Teste")
        self.assertEqual(document.cnpj_fornecedor, "28524508000108")
        self.assertEqual(document.nf_detalhe, "Serviço mensal de impressão")
        self.assertEqual(document.unidade_cnpj, "05029600000368")
        self.assertEqual(document.numero_nota, "12345")
        self.assertEqual(document.valor_nfs, Decimal("1500.45"))
        self.assertEqual(document.arquivo_xml, NFSE_XML)

    def test_parses_cancellation_event(self) -> None:
        """Reconhece o código 101101 como cancelamento."""
        document = NfseXmlParser().parse(CANCELLATION_XML)

        self.assertTrue(document.is_event)
        self.assertEqual(document.codigo_evento, "101101")
        self.assertEqual(document.situacao, "CANCELADA")

    def test_parses_service_description_from_alternative_layout(self) -> None:
        """Aceita Discriminacao quando o XML municipal não usa xDescServ."""
        alternative = NFSE_XML.replace(b"xDescServ", b"Discriminacao")

        document = NfseXmlParser().parse(alternative)

        self.assertEqual(document.nf_detalhe, "Serviço mensal de impressão")

    def test_rejects_unrelated_xml(self) -> None:
        """Arquivos XML alheios ao domínio não podem criar registros."""
        with self.assertRaises(XmlParseError):
            NfseXmlParser().parse(b"<root><value>1</value></root>")


if __name__ == "__main__":
    unittest.main()
