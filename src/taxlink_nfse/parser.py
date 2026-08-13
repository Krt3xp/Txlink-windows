"""Leitura tolerante de XMLs de NFS-e e eventos do padrão nacional.

Os fornecedores podem gerar XMLs com namespaces e pequenas diferenças de
estrutura. Por isso, o parser procura caminhos alternativos conhecidos em vez
de depender de um prefixo XML específico.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Iterable, Sequence

from taxlink_nfse.config import normalize_tax_id


class XmlParseError(ValueError):
    """Erro de conteúdo restrito ao arquivo atual; não encerra toda a varredura."""
    pass


@dataclass(frozen=True, slots=True)
class ParsedXmlDocument:
    """Representação normalizada de uma nota ou evento antes da persistência."""
    chave_acesso: str
    arquivo_xml: bytes
    fornecedor: str = ""
    cnpj_fornecedor: str = ""
    nf_detalhe: str = ""
    unidade_cnpj: str = ""
    codigo_evento: str = ""
    numero_nota: str = ""
    emissao: str = ""
    valor_nfs: Decimal | None = None
    nsu: int | None = None
    situacao: str = "NORMAL"
    is_event: bool = False


class NfseXmlParser:
    """Parser tolerante a namespaces para XMLs do leiaute nacional da NFS-e."""

    def parse_file(self, path: Path) -> ParsedXmlDocument:
        """Lê os bytes do arquivo para preservar integralmente o XML original."""
        try:
            xml_bytes = path.read_bytes()
        except OSError as exc:
            raise XmlParseError(f"Nao foi possivel ler {path}: {exc}") from exc
        return self.parse(xml_bytes)

    def parse(self, xml_bytes: bytes) -> ParsedXmlDocument:
        """Identifica se o documento é uma NFS-e ou um evento reconhecido."""
        try:
            root = ET.fromstring(xml_bytes)
        except ET.ParseError as exc:
            raise XmlParseError(f"XML invalido: {exc}") from exc

        # Uma nota possui infNFSe. Sem esse elemento, tentamos interpretar o
        # documento como evento vinculado pela chave de acesso.
        info = self._first_element(root, "infNFSe")
        if info is not None:
            return self._parse_invoice(root, info, xml_bytes)
        event = self._parse_event(root, xml_bytes)
        if event is not None:
            return event
        raise XmlParseError("O arquivo nao contem uma NFS-e nem um evento reconhecido.")

    def _parse_invoice(
        self, root: ET.Element, info: ET.Element, xml_bytes: bytes
    ) -> ParsedXmlDocument:
        """Extrai os campos necessários ao SQLite e ao MySQL de uma NFS-e."""
        chave = self.extract_access_key(root)
        if not chave:
            raise XmlParseError("NFS-e sem chave de acesso.")
        # Os caminhos alternativos cobrem variações observadas no leiaute.
        value = self._find_text(
            info,
            ("valores", "vServPrest", "vServ"),
            ("vServPrest", "vServ"),
            ("valores", "vServ"),
        )
        return ParsedXmlDocument(
            chave_acesso=chave,
            arquivo_xml=xml_bytes,
            fornecedor=self._find_text(
                info,
                ("prest", "xNome"),
                ("emit", "xNome"),
                ("prest", "razaoSocial"),
            ),
            cnpj_fornecedor=normalize_tax_id(
                self._find_text(
                    info, ("prest", "CNPJ"), ("prest", "CPF"), ("emit", "CNPJ")
                )
            ),
            # No leiaute nacional a descrição detalhada fica em xDescServ.
            # Os nomes adicionais atendem variações de layouts municipais.
            nf_detalhe=self._find_text(
                info,
                ("serv", "cServ", "xDescServ"),
                ("cServ", "xDescServ"),
                ("xDescServ",),
                ("Discriminacao",),
                ("discriminacao",),
                ("DescricaoServico",),
                ("descricaoServico",),
            ),
            unidade_cnpj=normalize_tax_id(
                self._find_text(
                    info,
                    ("toma", "CNPJ"),
                    ("toma", "CPF"),
                    ("dest", "CNPJ"),
                    ("dest", "CPF"),
                )
            ),
            numero_nota=self._find_text(info, ("nNFSe",), ("nDFSe",)),
            emissao=normalize_datetime(
                self._find_text(
                    info,
                    ("DPS", "infDPS", "dhEmi"),
                    ("infDPS", "dhEmi"),
                    ("dhEmi",),
                    ("dhProc",),
                )
            ),
            valor_nfs=parse_decimal(value),
            nsu=self._extract_nsu(root),
            situacao=self._find_text(info, ("cStat",)) or "NORMAL",
        )

    def _parse_event(
        self, root: ET.Element, xml_bytes: bytes
    ) -> ParsedXmlDocument | None:
        """Extrai chave, código, data e situação de um XML de evento."""
        chave = self.extract_access_key(root)
        event_code = ""
        event_description = ""
        # Alguns eventos codificam o tipo no nome do elemento, por exemplo
        # e101101. Outros usam tpEvento/tipoEvento; ambos são aceitos.
        for element in root.iter():
            match = re.fullmatch(r"e(\d{6})", self.local_name(element.tag), re.I)
            if match:
                event_code = match.group(1)
                event_description = self._find_text(element, ("xDesc",))
                break
        declared = self._find_text(root, ("tpEvento",), ("tipoEvento",))
        if not event_code and re.fullmatch(r"\d{6}", declared):
            event_code = declared
        description = " ".join(
            value
            for value in (
                declared,
                event_description,
                self.local_name(root.tag),
            )
            if value
        ).upper()
        if not chave or not (event_code or "EVENT" in description or "CANC" in description):
            return None

        # A situação amigável é mantida no SQLite. No MySQL, o contrato atual
        # recebe o código em nf_cod_evento.
        if event_code in {"101101", "105104", "305101", "110111"} or "CANC" in description:
            situacao = "CANCELADA"
        elif event_code in {"105102", "110112"} or "SUBST" in description:
            situacao = "SUBSTITUIDA"
        else:
            situacao = "EVENTO"
        return ParsedXmlDocument(
            chave_acesso=chave,
            arquivo_xml=xml_bytes,
            codigo_evento=event_code,
            emissao=normalize_datetime(
                self._find_text(root, ("dhEvento",), ("dhRecbto",), ("dhProc",))
            ),
            nsu=self._extract_nsu(root),
            situacao=situacao,
            is_event=True,
        )

    def extract_access_key(self, root: ET.Element) -> str:
        """Obtém e normaliza a chave tanto de notas quanto de eventos."""
        info = self._first_element(root, "infNFSe")
        if info is not None:
            raw_id = str(info.attrib.get("Id") or info.attrib.get("id") or "")
            normalized = normalize_access_key(raw_id)
            if normalized:
                return normalized
        return normalize_access_key(self._find_text(root, ("chNFSe",)))

    def _extract_nsu(self, root: ET.Element) -> int | None:
        """Lê NSU quando presente e ignora valores inválidos/negativos."""
        value = self._find_text(root, ("NSU",), ("nsu",))
        if not value:
            return None
        try:
            nsu = int(value)
        except ValueError:
            return None
        return nsu if nsu >= 0 else None

    def _find_text(self, root: ET.Element, *paths: Sequence[str]) -> str:
        """Retorna o primeiro texto não vazio encontrado nos caminhos dados."""
        for path in paths:
            nodes: Iterable[ET.Element]
            if len(path) == 1:
                nodes = (
                    item for item in root.iter() if self.local_name(item.tag) == path[0]
                )
            else:
                nodes = (
                    item for item in root.iter() if self.local_name(item.tag) == path[0]
                )
                for segment in path[1:]:
                    nodes = tuple(
                        child
                        for node in nodes
                        for child in list(node)
                        if self.local_name(child.tag) == segment
                    )
            for node in nodes:
                value = (node.text or "").strip()
                if value:
                    return value
        return ""

    def _first_element(self, root: ET.Element, local_name: str) -> ET.Element | None:
        """Localiza elemento ignorando o namespace escrito entre chaves."""
        return next(
            (item for item in root.iter() if self.local_name(item.tag) == local_name),
            None,
        )

    @staticmethod
    def local_name(tag: str) -> str:
        """Remove o namespace de uma tag ElementTree."""
        return tag.rsplit("}", 1)[-1]


def normalize_access_key(value: object) -> str:
    """Remove prefixos/separadores e padroniza a chave em maiúsculas."""
    normalized = re.sub(r"[^0-9A-Za-z]", "", str(value or ""))
    lowered = normalized.lower()
    if lowered.startswith("nfse"):
        normalized = normalized[4:]
    elif lowered.startswith("nfs"):
        normalized = normalized[3:]
    return normalized.upper()


def parse_decimal(value: object) -> Decimal | None:
    """Converte valor monetário sem usar ponto flutuante binário."""
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return Decimal(text.replace(",", "."))
    except InvalidOperation as exc:
        raise XmlParseError(f"Valor monetario invalido no XML: {text}") from exc


def normalize_datetime(value: object) -> str:
    """Normaliza datas ISO quando possível, preservando texto desconhecido."""
    text = str(value or "").strip()
    if not text:
        return ""
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).isoformat()
    except ValueError:
        return text
