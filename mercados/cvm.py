import csv
import datetime
import io
import re
import tempfile
import uuid
import zipfile
from contextlib import contextmanager
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import BinaryIO, Callable, Iterator, Optional, TextIO, TypeVar
from urllib.parse import urljoin

from lxml.html import document_fromstring

from mercados.utils import (
    BRT,
    REGEXP_CNPJ_SEPARATORS,
    USER_AGENT,
    create_session,
    download_files,
    parse_date,
    parse_iso_date,
    parse_iso_month,
    remove_espacos,
    slug,
)

_REGEXP_ASSUNTO = re.compile("^<spanOrder>(.*)</spanOrder>(.*)$", flags=re.DOTALL)
_REGEXP_EMPRESAS = re.compile("{ key:'([^']+)', value:'([^']+)'}", flags=re.DOTALL)
_REGEXP_DATAHORA = re.compile(
    r"^<spanOrder>[0-9]+</spanOrder> ([0-9]+/[0-9]+/[0-9]+)\s?([0-9]+:[0-9]+)?$", flags=re.DOTALL
)
_REGEXP_SEM_PARAMETROS = re.compile(r"^[a-zA-Z0-9_]+\(\)$", flags=re.DOTALL)  # TODO: remover?
_REGEXP_PARAMETROS = re.compile(r"^([a-zA-Z0-9_]+)\((.*?)\)$", flags=re.DOTALL)
_REGEXP_PARAMETROS_INTERNA = re.compile(r"'(.*?)'|(\d+)", flags=re.DOTALL)
_REGEXP_INFO_FUNCTION = re.compile('''class='fi-info'[^>]*onmouseover="([^>]*)"''', flags=re.DOTALL)
RAD_BASE_URL = "https://www.rad.cvm.gov.br/ENETWeb/"
_DESCRICAO_CLI = "Coleta notícias e faz buscas no RAD/EmpresaNet"
_Registro = TypeVar("_Registro")
# Colunas dos CSVs de companhias abertas do Portal de Dados Abertos, como publicadas em 2026-12
_COLUNAS_CADASTRO_COMPANHIAS = (
    "CNPJ_CIA",
    "DENOM_SOCIAL",
    "DENOM_COMERC",
    "DT_REG",
    "DT_CONST",
    "DT_CANCEL",
    "MOTIVO_CANCEL",
    "SIT",
    "DT_INI_SIT",
    "CD_CVM",
    "SETOR_ATIV",
    "TP_MERC",
    "CATEG_REG",
    "DT_INI_CATEG",
    "SIT_EMISSOR",
    "DT_INI_SIT_EMISSOR",
    "CONTROLE_ACIONARIO",
    "TP_ENDER",
    "LOGRADOURO",
    "COMPL",
    "BAIRRO",
    "MUN",
    "UF",
    "PAIS",
    "CEP",
    "DDD_TEL",
    "TEL",
    "DDD_FAX",
    "FAX",
    "EMAIL",
    "TP_RESP",
    "RESP",
    "DT_INI_RESP",
    "LOGRADOURO_RESP",
    "COMPL_RESP",
    "BAIRRO_RESP",
    "MUN_RESP",
    "UF_RESP",
    "PAIS_RESP",
    "CEP_RESP",
    "DDD_TEL_RESP",
    "TEL_RESP",
    "DDD_FAX_RESP",
    "FAX_RESP",
    "EMAIL_RESP",
    "CNPJ_AUDITOR",
    "AUDITOR",
)
_COLUNAS_DOCUMENTOS_COMPANHIAS = (
    "CNPJ_Companhia",
    "Nome_Companhia",
    "Codigo_CVM",
    "Data_Referencia",
    "Categoria",
    "Tipo",
    "Especie",
    "Assunto",
    "Data_Entrega",
    "Tipo_Apresentacao",
    "Protocolo_Entrega",
    "Versao",
    "Link_Download",
)


def _texto_ou_none(valor: str) -> str | None:
    """Tira os espaços das pontas e devolve `None` no lugar do texto vazio"""
    return valor.strip() or None


def _cnpj_ou_none(valor: str) -> str | None:
    """Tira a pontuação do CNPJ e devolve `None` no lugar do texto vazio"""
    return REGEXP_CNPJ_SEPARATORS.sub("", valor).strip() or None


def _data_ou_none(valor: str) -> datetime.date | None:
    """Converte a data no formato YYYY-MM-DD e devolve `None` no lugar do texto vazio"""
    data: datetime.date | None = parse_iso_date(valor)
    return data


def _data_obrigatoria(valor: str) -> datetime.date:
    """Converte a data no formato YYYY-MM-DD e levanta erro se ela não vier preenchida"""
    data = _data_ou_none(valor)
    if data is None:
        raise ValueError(f"Data obrigatória não preenchida: {valor!r}")
    return data


@contextmanager
def _abre_binario(arquivo: str | Path | BinaryIO) -> Iterator[BinaryIO]:
    """Abre o caminho em modo binário; o objeto de arquivo já aberto é usado como veio e não é fechado"""
    if isinstance(arquivo, (str, Path)):
        with Path(arquivo).open(mode="rb") as fobj:
            yield fobj
    else:
        yield arquivo


def _le_csv_dados_abertos(
    fobj: TextIO, colunas: tuple[str, ...], converte: Callable[[dict[str, str]], _Registro]
) -> Iterator[_Registro]:
    """
    Lê um CSV de companhias abertas do Portal de Dados Abertos e gera um registro convertido por linha

    Esses arquivos separam os campos com `;` e não delimitam campo com aspas (as aspas fazem parte do texto). O
    cabeçalho e o número de campos de cada linha são conferidos: coluna nova, ausente ou com outro nome levanta erro,
    em vez de o dado ser ignorado ou lido na coluna errada.
    """
    leitor = csv.reader(fobj, delimiter=";", quoting=csv.QUOTE_NONE)
    cabecalho = next(leitor, [])
    if sorted(cabecalho) != sorted(colunas):
        raise ValueError(f"Cabeçalho inesperado no CSV: {cabecalho!r} (esperado: {list(colunas)!r})")
    for campos in leitor:
        if not campos:
            continue
        if len(campos) != len(cabecalho):
            raise ValueError(f"Linha {leitor.line_num} do CSV tem {len(campos)} campos (esperado: {len(cabecalho)})")
        try:
            yield converte(dict(zip(cabecalho, campos)))
        except ValueError as exc:
            raise ValueError(f"Linha {leitor.line_num} do CSV não pode ser convertida: {exc}") from exc


@dataclass
class InformeDiarioFundo:
    fundo_cnpj: str
    data_competencia: datetime.date
    valor_captado: Decimal
    valor_resgatado: Decimal
    patrimonio_liquido: Decimal
    valor_cota: Decimal
    valor_carteira: Decimal = None
    fundo_tipo: str = None
    cotistas: int = None
    # Identificador da subclasse (coluna `ID_SUBCLASSE`, que não existe nos arquivos antigos). A mesma classe pode ter
    # mais de um informe na mesma data, um para cada subclasse. O tipo (`fundo_tipo`) também diferencia informes: no
    # arquivo de 2026-07 um mesmo CNPJ aparece na mesma data como `FI` e como `CLASSES - FIF`, sem subclasse.
    codigo_subclasse: str | None = None

    @classmethod
    def from_dict(cls, row):
        cnpj_fundo = row["cnpj_fundo"] if "cnpj_fundo" in row else row["cnpj_fundo_classe"]
        tp_fundo = row.get("tp_fundo") if "tp_fundo" in row else row.get("tp_fundo_classe")  # Não existe para 201901
        return cls(
            codigo_subclasse=row.get("id_subclasse") or None,
            data_competencia=parse_iso_date(row["dt_comptc"]),
            cotistas=int(row["nr_cotst"]) if row["nr_cotst"] else None,  # Não existe em alguns registros de 2004
            fundo_tipo=tp_fundo,
            fundo_cnpj=REGEXP_CNPJ_SEPARATORS.sub("", cnpj_fundo).strip(),
            valor_captado=Decimal(row["captc_dia"]) if row["captc_dia"] else None,
            valor_resgatado=Decimal(row["resg_dia"]) if row["resg_dia"] else None,
            patrimonio_liquido=Decimal(row["vl_patrim_liq"]) if row["vl_patrim_liq"] else None,
            valor_cota=Decimal(row["vl_quota"]) if row["vl_quota"] else None,
            valor_carteira=Decimal(row["vl_total"]) if row["vl_total"] else None,
        )

    def serialize(self) -> dict[str, Decimal | int | str | datetime.date | None]:
        return {
            "fundo_cnpj": self.fundo_cnpj,
            "data_competencia": self.data_competencia,
            "valor_captado": self.valor_captado,
            "valor_resgatado": self.valor_resgatado,
            "patrimonio_liquido": self.patrimonio_liquido,
            "valor_cota": self.valor_cota,
            "valor_carteira": self.valor_carteira,
            "fundo_tipo": self.fundo_tipo,
            "cotistas": self.cotistas,
            "codigo_subclasse": self.codigo_subclasse,
        }


@dataclass
class CompanhiaAberta:
    """
    Linha do cadastro de companhias abertas do Portal de Dados Abertos da CVM

    A mesma companhia (`codigo_cvm`) aparece em mais de uma linha quando é registrada em mais de um tipo de mercado:
    essas linhas só diferem em `tipo_mercado`. Os campos com sufixo `_responsavel` são do responsável pela companhia
    perante a CVM (em geral, o diretor de relações com investidores).
    """

    cnpj: str
    denominacao_social: str
    denominacao_comercial: str | None
    data_registro: datetime.date | None
    data_constituicao: datetime.date | None
    data_cancelamento: datetime.date | None
    motivo_cancelamento: str | None
    situacao: str
    data_inicio_situacao: datetime.date | None
    codigo_cvm: int
    setor_atividade: str | None
    tipo_mercado: str | None
    categoria_registro: str | None
    data_inicio_categoria: datetime.date | None
    situacao_emissor: str | None
    data_inicio_situacao_emissor: datetime.date | None
    controle_acionario: str | None
    tipo_endereco: str | None
    logradouro: str | None
    complemento: str | None
    bairro: str | None
    municipio: str | None
    uf: str | None
    pais: str | None
    cep: str | None
    ddd_telefone: str | None
    telefone: str | None
    ddd_fax: str | None
    fax: str | None
    email: str | None
    tipo_responsavel: str | None
    responsavel: str | None
    data_inicio_responsavel: datetime.date | None
    logradouro_responsavel: str | None
    complemento_responsavel: str | None
    bairro_responsavel: str | None
    municipio_responsavel: str | None
    uf_responsavel: str | None
    pais_responsavel: str | None
    cep_responsavel: str | None
    ddd_telefone_responsavel: str | None
    telefone_responsavel: str | None
    ddd_fax_responsavel: str | None
    fax_responsavel: str | None
    email_responsavel: str | None
    auditor_cnpj: str | None
    auditor: str | None

    @classmethod
    def from_dict(cls, row: dict[str, str]) -> "CompanhiaAberta":
        return cls(
            cnpj=REGEXP_CNPJ_SEPARATORS.sub("", row["CNPJ_CIA"]).strip(),
            denominacao_social=row["DENOM_SOCIAL"].strip(),
            denominacao_comercial=_texto_ou_none(row["DENOM_COMERC"]),
            data_registro=_data_ou_none(row["DT_REG"]),
            data_constituicao=_data_ou_none(row["DT_CONST"]),
            data_cancelamento=_data_ou_none(row["DT_CANCEL"]),
            motivo_cancelamento=_texto_ou_none(row["MOTIVO_CANCEL"]),
            situacao=row["SIT"].strip(),
            data_inicio_situacao=_data_ou_none(row["DT_INI_SIT"]),
            codigo_cvm=int(row["CD_CVM"]),
            setor_atividade=_texto_ou_none(row["SETOR_ATIV"]),
            tipo_mercado=_texto_ou_none(row["TP_MERC"]),
            categoria_registro=_texto_ou_none(row["CATEG_REG"]),
            data_inicio_categoria=_data_ou_none(row["DT_INI_CATEG"]),
            situacao_emissor=_texto_ou_none(row["SIT_EMISSOR"]),
            data_inicio_situacao_emissor=_data_ou_none(row["DT_INI_SIT_EMISSOR"]),
            controle_acionario=_texto_ou_none(row["CONTROLE_ACIONARIO"]),
            tipo_endereco=_texto_ou_none(row["TP_ENDER"]),
            logradouro=_texto_ou_none(row["LOGRADOURO"]),
            complemento=_texto_ou_none(row["COMPL"]),
            bairro=_texto_ou_none(row["BAIRRO"]),
            municipio=_texto_ou_none(row["MUN"]),
            uf=_texto_ou_none(row["UF"]),
            pais=_texto_ou_none(row["PAIS"]),
            cep=_texto_ou_none(row["CEP"]),
            ddd_telefone=_texto_ou_none(row["DDD_TEL"]),
            telefone=_texto_ou_none(row["TEL"]),
            ddd_fax=_texto_ou_none(row["DDD_FAX"]),
            fax=_texto_ou_none(row["FAX"]),
            email=_texto_ou_none(row["EMAIL"]),
            tipo_responsavel=_texto_ou_none(row["TP_RESP"]),
            responsavel=_texto_ou_none(row["RESP"]),
            data_inicio_responsavel=_data_ou_none(row["DT_INI_RESP"]),
            logradouro_responsavel=_texto_ou_none(row["LOGRADOURO_RESP"]),
            complemento_responsavel=_texto_ou_none(row["COMPL_RESP"]),
            bairro_responsavel=_texto_ou_none(row["BAIRRO_RESP"]),
            municipio_responsavel=_texto_ou_none(row["MUN_RESP"]),
            uf_responsavel=_texto_ou_none(row["UF_RESP"]),
            pais_responsavel=_texto_ou_none(row["PAIS_RESP"]),
            cep_responsavel=_texto_ou_none(row["CEP_RESP"]),
            ddd_telefone_responsavel=_texto_ou_none(row["DDD_TEL_RESP"]),
            telefone_responsavel=_texto_ou_none(row["TEL_RESP"]),
            ddd_fax_responsavel=_texto_ou_none(row["DDD_FAX_RESP"]),
            fax_responsavel=_texto_ou_none(row["FAX_RESP"]),
            email_responsavel=_texto_ou_none(row["EMAIL_RESP"]),
            auditor_cnpj=_cnpj_ou_none(row["CNPJ_AUDITOR"]),
            auditor=_texto_ou_none(row["AUDITOR"]),
        )

    def serialize(self) -> dict[str, int | str | datetime.date | None]:
        return {
            "cnpj": self.cnpj,
            "denominacao_social": self.denominacao_social,
            "denominacao_comercial": self.denominacao_comercial,
            "data_registro": self.data_registro,
            "data_constituicao": self.data_constituicao,
            "data_cancelamento": self.data_cancelamento,
            "motivo_cancelamento": self.motivo_cancelamento,
            "situacao": self.situacao,
            "data_inicio_situacao": self.data_inicio_situacao,
            "codigo_cvm": self.codigo_cvm,
            "setor_atividade": self.setor_atividade,
            "tipo_mercado": self.tipo_mercado,
            "categoria_registro": self.categoria_registro,
            "data_inicio_categoria": self.data_inicio_categoria,
            "situacao_emissor": self.situacao_emissor,
            "data_inicio_situacao_emissor": self.data_inicio_situacao_emissor,
            "controle_acionario": self.controle_acionario,
            "tipo_endereco": self.tipo_endereco,
            "logradouro": self.logradouro,
            "complemento": self.complemento,
            "bairro": self.bairro,
            "municipio": self.municipio,
            "uf": self.uf,
            "pais": self.pais,
            "cep": self.cep,
            "ddd_telefone": self.ddd_telefone,
            "telefone": self.telefone,
            "ddd_fax": self.ddd_fax,
            "fax": self.fax,
            "email": self.email,
            "tipo_responsavel": self.tipo_responsavel,
            "responsavel": self.responsavel,
            "data_inicio_responsavel": self.data_inicio_responsavel,
            "logradouro_responsavel": self.logradouro_responsavel,
            "complemento_responsavel": self.complemento_responsavel,
            "bairro_responsavel": self.bairro_responsavel,
            "municipio_responsavel": self.municipio_responsavel,
            "uf_responsavel": self.uf_responsavel,
            "pais_responsavel": self.pais_responsavel,
            "cep_responsavel": self.cep_responsavel,
            "ddd_telefone_responsavel": self.ddd_telefone_responsavel,
            "telefone_responsavel": self.telefone_responsavel,
            "ddd_fax_responsavel": self.ddd_fax_responsavel,
            "fax_responsavel": self.fax_responsavel,
            "email_responsavel": self.email_responsavel,
            "auditor_cnpj": self.auditor_cnpj,
            "auditor": self.auditor,
        }


@dataclass
class DocumentoCompanhiaAberta:
    """
    Documento periódico ou eventual (IPE) entregue por uma companhia aberta, como listado no Portal de Dados Abertos

    O arquivo não tem identificador único de documento: o protocolo vem vazio em parte das linhas e há linhas
    repetidas por inteiro. Nos arquivos de 2025 e 2026, `url_download` é o campo que distingue um documento do outro.
    """

    companhia_cnpj: str
    companhia_nome: str
    codigo_cvm: int
    data_referencia: datetime.date | None
    categoria: str
    tipo: str | None
    especie: str | None
    assunto: str | None
    data_entrega: datetime.date
    tipo_apresentacao: str
    protocolo: str | None
    versao: int
    url_download: str

    @classmethod
    def from_dict(cls, row: dict[str, str]) -> "DocumentoCompanhiaAberta":
        return cls(
            companhia_cnpj=REGEXP_CNPJ_SEPARATORS.sub("", row["CNPJ_Companhia"]).strip(),
            companhia_nome=row["Nome_Companhia"].strip(),
            codigo_cvm=int(row["Codigo_CVM"]),
            data_referencia=_data_ou_none(row["Data_Referencia"]),
            categoria=row["Categoria"].strip(),
            tipo=_texto_ou_none(row["Tipo"]),
            especie=_texto_ou_none(row["Especie"]),
            assunto=_texto_ou_none(row["Assunto"]),
            data_entrega=_data_obrigatoria(row["Data_Entrega"]),
            tipo_apresentacao=row["Tipo_Apresentacao"].strip(),
            protocolo=_texto_ou_none(row["Protocolo_Entrega"]),
            versao=int(row["Versao"]),
            url_download=row["Link_Download"].strip(),
        )

    def serialize(self) -> dict[str, int | str | datetime.date | None]:
        return {
            "companhia_cnpj": self.companhia_cnpj,
            "companhia_nome": self.companhia_nome,
            "codigo_cvm": self.codigo_cvm,
            "data_referencia": self.data_referencia,
            "categoria": self.categoria,
            "tipo": self.tipo,
            "especie": self.especie,
            "assunto": self.assunto,
            "data_entrega": self.data_entrega,
            "tipo_apresentacao": self.tipo_apresentacao,
            "protocolo": self.protocolo,
            "versao": self.versao,
            "url_download": self.url_download,
        }


@dataclass
class ContaBalancete:
    codigo: int
    descricao: str
    data_inicio: datetime.date
    data_fim: Optional[datetime.date] = None
    normal: Optional[bool] = None
    retificadora: Optional[bool] = None
    conta_superior: Optional[int] = None

    def serialize(self):
        return {
            "codigo": self.codigo,
            "descricao": self.descricao,
            "data_inicio": self.data_inicio,
            "data_fim": self.data_fim,
            "normal": self.normal,
            "retificadora": self.retificadora,
            "conta_superior": self.conta_superior,
        }


@dataclass
class ItemBalanceteFundo:
    """
    Representa um item do balancete de fundos de investimento

    O mapeamento da lista de contas/códigos está disponível em `CVM.contas_balancete_fundo()` ou em:
    <https://cvmweb.cvm.gov.br/SWB/Sistemas/SCW/PadroesXML/ListaPlanoContasCOFI.aspx>
    """

    fundo_tipo_classe: str
    fundo_cnpj: str
    data_competencia: datetime.date
    plano_conta: str
    codigo_conta: int
    saldo: Decimal

    @classmethod
    def from_dict(cls, row):
        if not row["CD_CONTA_BALCTE"] and not row["VL_SALDO_BALCTE"]:
            return None
        row_copy = {key.lower(): value for key, value in row.items()}
        classe = row_copy.pop("tp_fundo_classe", None) or row_copy.pop(
            "tp_fundo"
        )  # 2013 não tem, estruturado é tp_fundo
        cnpj = row_copy.pop("cnpj_fundo_classe", None) or row_copy.pop("cnpj_fundo")  # 2013 não tem "_classe"
        obj = cls(
            fundo_tipo_classe=classe,
            fundo_cnpj=REGEXP_CNPJ_SEPARATORS.sub("", cnpj).strip(),
            data_competencia=parse_iso_date(row_copy.pop("dt_comptc")),
            plano_conta=row_copy.pop("plano_conta_balcte"),
            codigo_conta=int(row_copy.pop("cd_conta_balcte")),
            saldo=Decimal(row_copy.pop("vl_saldo_balcte")),
        )
        if row_copy:
            raise ValueError(f"Item de balancete não pode ser extraído - campos extras: {', '.join(row_copy.keys())}")
        return obj

    def serialize(self):
        return {
            "fundo_tipo_classe": self.fundo_tipo_classe,
            "fundo_cnpj": self.fundo_cnpj,
            "data_competencia": self.data_competencia,
            "plano_conta": self.plano_conta,
            "codigo_conta": self.codigo_conta,
            "saldo": self.saldo,
        }


@dataclass
class Noticia:
    titulo: str
    link: str
    data: datetime.date
    descricao: str

    def serialize(self):
        return {
            "titulo": self.titulo,
            "link": self.link,
            "data": self.data,
            "descricao": self.descricao,
        }


class CVM:
    def __init__(self, user_agent: str = USER_AGENT, proxy: str | None = None, timeout: float = 15.0) -> None:
        self.session = create_session(user_agent=user_agent, proxy=proxy)
        self.timeout = timeout

    def noticias(self):
        url = "https://www.gov.br/cvm/pt-br/assuntos/noticias"
        params = {"b_size": 60, "b_start:int": 0}
        finished = False
        while not finished:
            response = self.session.get(url, params=params, timeout=self.timeout)
            response.raise_for_status()
            tree = document_fromstring(response.text)
            items = tree.xpath("//ul[contains(@class, 'noticias')]/li")
            for li in items:
                row = {
                    "titulo": li.xpath(".//h2/a/text()")[0].strip(),
                    "link": li.xpath(".//h2/a/@href")[0].strip(),
                    "data": li.xpath(".//span[@class = 'data']/text()")[0].strip(),
                    "descricao": " ".join(
                        item.strip() for item in li.xpath(".//span[@class = 'descricao']/text()") if item.strip()
                    ),
                }
                row["data"] = parse_date("br-date", row["data"])
                yield Noticia(**row)
            params["b_start:int"] += 60
            finished = len(items) != params["b_size"]

    @staticmethod
    def url_informe_diario_fundo(ano_mes: datetime.date | str) -> str:
        if isinstance(ano_mes, str):
            ano_mes = parse_iso_month(ano_mes)
        if (ano_mes.year, ano_mes.month) >= (2021, 1):
            return f"https://dados.cvm.gov.br/dados/FI/DOC/INF_DIARIO/DADOS/inf_diario_fi_{ano_mes.year}{ano_mes.month:02d}.zip"
        else:
            return f"https://dados.cvm.gov.br/dados/FI/DOC/INF_DIARIO/DADOS/HIST/inf_diario_fi_{ano_mes.year}.zip"

    @staticmethod
    def le_zip_informe_diario_fundo(
        arquivo: str | Path | BinaryIO, ano_mes: datetime.date | str
    ) -> Iterator[InformeDiarioFundo]:
        """
        Lê um arquivo ZIP de informe diário já baixado e gera um `InformeDiarioFundo` por linha do mês pedido

        Não faz requisições: use junto com `url_informe_diario_fundo` quando o download é feito (e guardado em disco)
        por quem chama.

        :param arquivo: caminho do ZIP ou objeto de arquivo binário
        :param ano_mes: mês dos informes (`datetime.date` ou string nos formatos YYYY-MM ou YYYY-MM-DD)
        """
        if isinstance(ano_mes, str):
            ano_mes = parse_iso_month(ano_mes)
        with zipfile.ZipFile(arquivo) as zf:
            if len(zf.filelist) == 1:
                # A partir de 2021 os arquivos ZIP são mensais e existe apenas 1 CSV por ZIP
                inner_filename = zf.filelist[0].filename
            else:
                # Antes de 2021 os ZIPs contém 12 CSVs, um para cada mês. Baixamos o ZIP inteiro e selecionamos apenas
                # o CSV do mês de interesse.
                expected_filename = f"inf_diario_fi_{ano_mes.year}{ano_mes.month:02d}.csv"
                result = [info.filename for info in zf.filelist if info.filename == expected_filename]
                if not result:
                    filenames = ", ".join(sorted(info.filename for info in zf.filelist))
                    raise RuntimeError(
                        f"CSV de informe mensal não encontrado no ZIP - arquivos disponíveis: {filenames}"
                    )
                inner_filename = result[0]
            with io.TextIOWrapper(zf.open(inner_filename, mode="r"), encoding="iso-8859-1") as fobj:
                for row in csv.DictReader(fobj, delimiter=";"):
                    yield InformeDiarioFundo.from_dict({key.lower(): value for key, value in row.items()})

    def informe_diario_fundo(self, ano_mes: datetime.date | str) -> Iterator[InformeDiarioFundo]:
        """
        Baixa e converte o arquivo ZIP de informe diário para todos os fundos de um determinado mês

        Nota: `ano_mes` pode ser uma string nos formatos YYYY-MM ou YYYY-MM-DD ou um `datetime.date`. Nos casos em que
        o dia é especificado, ele é ignorado.
        """
        # TODO: guardar em cache esse arquivo!
        if isinstance(ano_mes, str):
            ano_mes = parse_iso_month(ano_mes)
        url = self.url_informe_diario_fundo(ano_mes)
        response = self.session.get(url, timeout=self.timeout)
        response.raise_for_status()
        zip_fobj = io.BytesIO(response.content)
        yield from self.le_zip_informe_diario_fundo(zip_fobj, ano_mes)

    @staticmethod
    def url_cadastro_companhias_abertas() -> str:
        """URL do CSV com o cadastro de todas as companhias abertas, inclusive as de registro cancelado"""
        return "https://dados.cvm.gov.br/dados/CIA_ABERTA/CAD/DADOS/cad_cia_aberta.csv"

    @staticmethod
    def le_csv_cadastro_companhias_abertas(arquivo: str | Path | BinaryIO) -> Iterator[CompanhiaAberta]:
        """
        Lê o CSV do cadastro de companhias abertas já baixado e gera uma `CompanhiaAberta` por linha, na ordem do
        arquivo

        Não faz requisições nem guarda o arquivo inteiro em memória: use junto com `url_cadastro_companhias_abertas`
        quando o download é feito (e guardado em disco) por quem chama.

        :param arquivo: caminho do CSV ou objeto de arquivo binário (o arquivo vem em ISO-8859-1)
        """
        with _abre_binario(arquivo) as binario:
            fobj = io.TextIOWrapper(binario, encoding="iso-8859-1", newline="")
            try:
                yield from _le_csv_dados_abertos(fobj, _COLUNAS_CADASTRO_COMPANHIAS, CompanhiaAberta.from_dict)
            finally:
                fobj.detach()  # Quem abriu o arquivo binário é quem o fecha

    def cadastro_companhias_abertas(self) -> Iterator[CompanhiaAberta]:
        """Baixa e converte o cadastro de companhias abertas (uma linha por companhia e tipo de mercado)"""
        response = self.session.get(self.url_cadastro_companhias_abertas(), timeout=self.timeout)
        response.raise_for_status()
        yield from self.le_csv_cadastro_companhias_abertas(io.BytesIO(response.content))

    @staticmethod
    def url_documentos_companhias_abertas(ano: int) -> str:
        """URL do ZIP com os documentos periódicos e eventuais (IPE) entregues pelas companhias abertas em um ano"""
        return f"https://dados.cvm.gov.br/dados/CIA_ABERTA/DOC/IPE/DADOS/ipe_cia_aberta_{ano}.zip"

    @staticmethod
    def le_zip_documentos_companhias_abertas(arquivo: str | Path | BinaryIO) -> Iterator[DocumentoCompanhiaAberta]:
        """
        Lê o ZIP anual de documentos (IPE) já baixado e gera um `DocumentoCompanhiaAberta` por linha, na ordem do
        arquivo

        Não faz requisições nem guarda o arquivo inteiro em memória: use junto com `url_documentos_companhias_abertas`
        quando o download é feito (e guardado em disco) por quem chama. Linhas repetidas no arquivo saem repetidas.

        :param arquivo: caminho do ZIP ou objeto de arquivo binário
        """
        with zipfile.ZipFile(arquivo) as zf:
            if len(zf.filelist) != 1:
                filenames = ", ".join(sorted(info.filename for info in zf.filelist))
                raise RuntimeError(f"ZIP de documentos deveria ter um único CSV - arquivos encontrados: {filenames}")
            with io.TextIOWrapper(
                zf.open(zf.filelist[0].filename, mode="r"), encoding="iso-8859-1", newline=""
            ) as fobj:
                yield from _le_csv_dados_abertos(
                    fobj, _COLUNAS_DOCUMENTOS_COMPANHIAS, DocumentoCompanhiaAberta.from_dict
                )

    def documentos_companhias_abertas(self, ano: int) -> Iterator[DocumentoCompanhiaAberta]:
        """Baixa e converte o ZIP dos documentos (IPE) entregues pelas companhias abertas em um ano"""
        response = self.session.get(self.url_documentos_companhias_abertas(ano), timeout=self.timeout)
        response.raise_for_status()
        yield from self.le_zip_documentos_companhias_abertas(io.BytesIO(response.content))

    def contas_fundos(self):
        response = self.session.get(
            "https://cvmweb.cvm.gov.br/SWB/Sistemas/SCW/PadroesXML/ListaPlanoContasCOFI.aspx",
            timeout=self.timeout,
        )
        response.raise_for_status()
        tree = document_fromstring(response.content)
        table = []
        for row in tree.xpath("//table/tr"):
            cols = [col.xpath("string(.)") for col in row.xpath(".//td")]
            table.append(cols)
        header = table[0]
        if header != ["Código", "Descrição", "Data Início", "Data Fim", "Normal(N)/Retificadora(R)", "Conta Superior"]:
            raise RuntimeError("Cabeçalho da tabela diferente do esperado")
        result = []
        for item in table[1:]:
            row = dict(zip(header, item))
            data_inicio = row["Data Início"]
            data_fim = row["Data Fim"]
            result.append(
                ContaBalancete(
                    codigo=int(row["Código"]),
                    descricao=row["Descrição"].strip(),
                    data_inicio=parse_date("br-date", data_inicio) if data_inicio else None,
                    data_fim=parse_date(data_fim) if data_fim else None,
                    normal="N" in row["Normal(N)/Retificadora(R)"],
                    retificadora="R" in row["Normal(N)/Retificadora(R)"],
                    conta_superior=int(row["Conta Superior"]),
                )
            )
        return result

    def url_balancete_fundo_investimento(self, ano_mes: datetime.date | str):
        if isinstance(ano_mes, str):
            ano_mes = parse_iso_month(ano_mes)
        if ano_mes >= datetime.date(2015, 1, 1):
            return f"https://dados.cvm.gov.br/dados/FI/DOC/BALANCETE/DADOS/balancete_fi_{ano_mes.year}{ano_mes.month:02d}.zip"
        else:
            return f"https://dados.cvm.gov.br/dados/FI/DOC/BALANCETE/DADOS/HIST/balancete_fi_{ano_mes.year}{ano_mes.month:02d}.zip"

    def url_balancete_fundo_estruturado(self, ano_mes: datetime.date | str):
        if isinstance(ano_mes, str):
            ano_mes = parse_iso_month(ano_mes)
        if ano_mes >= datetime.date(2024, 1, 1):
            return f"https://dados.cvm.gov.br/dados/FIE/DOC/BALANCETE/DADOS/balancete_fie_{ano_mes.year}{ano_mes.month:02d}.zip"
        else:
            return f"https://dados.cvm.gov.br/dados/FIE/DOC/BALANCETE/DADOS/HIST/balancete_fie_{ano_mes.year}.zip"

    def _le_zip_balancete(self, zip_filename):
        zf = zipfile.ZipFile(zip_filename)
        if len(zf.filelist) != 1:
            filenames = ", ".join(sorted(info.filename for info in zf.filelist))
            raise RuntimeError(f"Esperado apenas um arquivo dentro do ZIP de balancete, encontrados: {filenames}")
        for file_info in zf.filelist:
            with io.TextIOWrapper(zf.open(file_info.filename, mode="r"), encoding="iso-8859-1") as fobj:
                for row in csv.DictReader(fobj, delimiter=";"):
                    obj = ItemBalanceteFundo.from_dict(row)
                    if obj is not None:
                        yield obj

    def balancete_fundo_investimento(self, ano_mes: datetime.date | str):
        # TODO: guardar em cache esse arquivo!
        if isinstance(ano_mes, str):
            ano_mes = parse_iso_month(ano_mes)
        url = self.url_balancete_fundo_investimento(ano_mes)
        response = self.session.get(url, timeout=self.timeout)
        response.raise_for_status()
        zip_fobj = io.BytesIO(response.content)
        yield from self._le_zip_balancete(zip_fobj)

    def balancete_fundo_estruturado(self, ano_mes: datetime.date | str):
        # TODO: guardar em cache esse arquivo!
        if isinstance(ano_mes, str):
            ano_mes = parse_iso_month(ano_mes)
        url = self.url_balancete_fundo_estruturado(ano_mes)
        response = self.session.get(url, timeout=self.timeout)
        response.raise_for_status()
        zip_fobj = io.BytesIO(response.content)
        # TODO: deveria extrair de maneira diferente o ZIP anual e o mensal?
        yield from self._le_zip_balancete(zip_fobj)

    def __cadastro_fundos(self):
        # TODO: criar dataclass e finalizar implementação
        url = "https://dados.cvm.gov.br/dados/FI/CAD/DADOS/cad_fi.csv"
        with tempfile.NamedTemporaryFile(suffix=".csv") as temp:
            download_filename = Path(temp.name)
            download_files([url], [download_filename])
            with download_filename.open(encoding="iso-8859-1") as fobj:
                reader = csv.DictReader(fobj, delimiter=";")
                for row in reader:
                    yield {
                        # "dt_cancel"::date AS "dt_cancel",
                        # "dt_const"::date AS "dt_const",
                        # "dt_fim_exerc"::date AS "dt_fim_exerc",
                        # "dt_ini_ativ"::date AS "dt_ini_ativ",
                        # "dt_ini_classe"::date AS "dt_ini_classe",
                        # "dt_ini_exerc"::date AS "dt_ini_exerc",
                        # "dt_ini_sit"::date AS "dt_ini_sit",
                        # "dt_patrim_liq"::date AS "dt_patrim_liq",
                        # "dt_reg"::date AS "dt_reg",
                        # "admin"::varchar(84) AS "admin",
                        # "auditor"::varchar(73) AS "auditor",
                        # "cd_cvm"::int AS "cd_cvm",
                        # "classe"::varchar(23) AS "classe",
                        # "cnpj_admin"::varchar(18) AS "cnpj_admin",
                        # "cnpj_auditor"::varchar(18) AS "cnpj_auditor",
                        # "cnpj_controlador"::varchar(18) AS "cnpj_controlador",
                        # "cnpj_custodiante"::varchar(18) AS "cnpj_custodiante",
                        # "cnpj_fundo"::varchar(18) AS "cnpj_fundo",
                        # "condom"::varchar(7) AS "condom",
                        # "controlador"::varchar(80) AS "controlador",
                        # "cpf_cnpj_gestor"::varchar(18) AS "cpf_cnpj_gestor",
                        # "custodiante"::varchar(80) AS "custodiante",
                        # "denom_social"::varchar(100) AS "denom_social",
                        # "diretor"::varchar(44) AS "diretor",
                        # "entid_invest"::varchar(1) AS "entid_invest",
                        # "fundo_cotas"::varchar(1) AS "fundo_cotas",
                        # "fundo_exclusivo"::varchar(1) AS "fundo_exclusivo",
                        # "gestor"::varchar(97) AS "gestor",
                        # "inf_taxa_adm"::text AS "inf_taxa_adm",
                        # "inf_taxa_perfm"::text AS "inf_taxa_perfm",
                        # "pf_pj_gestor"::varchar(2) AS "pf_pj_gestor",
                        # "publico_alvo"::varchar(13) AS "publico_alvo",
                        # "rentab_fundo"::varchar(55) AS "rentab_fundo",
                        # "sit"::varchar(23) AS "sit",
                        # "taxa_adm"::varchar(7) AS "taxa_adm",
                        # "taxa_perfm"::varchar(5) AS "taxa_perfm",
                        # "tp_fundo"::varchar(11) AS "tp_fundo",
                        # "trib_lprazo"::varchar(3) AS "trib_lprazo",
                        # "vl_patrim_liq"::varchar(15) AS "vl_patrim_liq"
                    }


def extrai_datahora(valor, timezone=BRT):
    resultado = _REGEXP_DATAHORA.findall(valor)
    if not resultado:
        return None
    data, hora = resultado[0]
    if not hora:
        return datetime.datetime.strptime(data, "%d/%m/%Y").replace(tzinfo=timezone)
    else:
        return datetime.datetime.strptime(f"{data} {hora}", "%d/%m/%Y %H:%M").replace(tzinfo=timezone)


def extrai_parametros(valor):
    result = _REGEXP_PARAMETROS.match(valor.replace("\xa0", " "))
    if not result:
        raise ValueError(f"`valor` não está no formato de chamada de função JS: {repr(valor)}")
    function_name = result.group(1)
    params_str = result.group(2)
    params = _REGEXP_PARAMETROS_INTERNA.findall(params_str)
    return function_name, [param[0] if param[0] else param[1] for param in params]


@dataclass
class DocumentoEmpresa:
    codigo_empresa: str
    empresa: str
    categoria: str
    datahora_entrega: datetime.datetime
    situacao: str
    modalidade: str
    url_download: str
    id: int = None
    protocolo: str = None
    url_visualizacao: str = None
    versao: int = None
    subcategoria: str = None
    assunto: str = None
    datahora_referencia: datetime.datetime = None
    especie: str = None
    tipo: str = None
    detalhe_publicacao: str = None

    def serialize(self):
        return {
            "uuid": self.uuid,
            "codigo_empresa": self.codigo_empresa,
            "empresa": self.empresa,
            "categoria": self.categoria,
            "datahora_entrega": self.datahora_entrega,
            "situacao": self.situacao,
            "modalidade": self.modalidade,
            "url_download": self.url_download,
            "id": self.id,
            "protocolo": self.protocolo,
            "url_visualizacao": self.url_visualizacao,
            "versao": self.versao,
            "subcategoria": self.subcategoria,
            "assunto": self.assunto,
            "datahora_referencia": self.datahora_referencia,
            "especie": self.especie,
            "tipo": self.tipo,
            "detalhe_publicacao": self.detalhe_publicacao,
        }

    @property
    def uuid(self):
        """Gera identificador único offline via URLid do Brasil.IO para o documento.

        O identificador é gerado a partir de diversos campos do documento, como ID, código da empresa, modalidade,
        categoria, tipo, espécie e data/hora de entrega, de forma a ser um conjunto realmente único.
        """
        unique_data = [
            self.id,
            self.codigo_empresa,
            self.modalidade,
            self.categoria,
            self.tipo,
            self.especie,
            self.datahora_entrega.isoformat() if self.datahora_entrega else None,
        ]
        values = [slug(value) if value is not None else "" for value in unique_data]
        internal_id = "-".join(values)
        return uuid.uuid5(uuid.NAMESPACE_URL, f"https://id.brasil.io/cvm-rad-doc/v1/{internal_id}/")

    @classmethod
    def from_data(cls, data):
        """Instancia DocumentoEmpresa a partir de um registro bruto retornado pelo RAD.

        Formato do registro:
        - Os registros são delimitados por "$&&*" e os campos por "$&".
        - Ordem dos campos: codigo_empresa, empresa, categoria, subcategoria, assunto, datahora_referencia,
          datahora_entrega, situacao, versao, modalidade, campo_11, campo_12.
        - Os campos 11 e 12 contêm trechos de HTML com funções JavaScript (ex.: OpenDownloadDocumentos e OpenPopUpVer),
          dos quais são extraídos identificadores, protocolos e URLs.

        Normalização de rótulos:
        - Campos categóricos (categoria, subcategoria, situacao, modalidade, especie e tipo) têm espaços consecutivos
          removidos via `remove_espacos()`. Isso garante correspondência exata de string com as chaves retornadas por
          `RAD.categorias()`.
        - Textos livres (assunto e detalhe_publicacao) preservam seu espaçamento original.
        """
        header = [
            "codigo_empresa",
            "empresa",
            "categoria",
            "subcategoria",
            "assunto",
            "datahora_referencia",
            "datahora_entrega",
            "situacao",
            "versao",
            "modalidade",
            "campo_11",
            "campo_12",
        ]
        values = [value.strip() for value in data.split("$&")]
        row = dict(zip(header, values))
        row["versao"] = int(row["versao"]) if row["versao"] not in ("", "-") else None
        row["datahora_referencia"] = extrai_datahora(row["datahora_referencia"])
        row["datahora_entrega"] = extrai_datahora(row["datahora_entrega"])
        row["especie"] = None
        if row["assunto"]:
            row["assunto"], row["especie"] = [item.strip() for item in _REGEXP_ASSUNTO.findall(row["assunto"])[0]]
            row["assunto"] = row["assunto"] if row["assunto"] not in ("", "-") else None
            row["especie"] = row["especie"] if row["especie"] not in ("", "-") else None
        html = row["campo_11"]
        tree = document_fromstring(html)
        search_on_click = tree.xpath("//i[@class='fi-page-search']/@onclick")
        row["url_visualizacao"] = ""
        if search_on_click:
            search_function, search_params = extrai_parametros(search_on_click[0])
            if search_params:
                assert search_function in (
                    "OpenPopUpVer",
                    "VisualizaArquivo_ITR_DFP_IAN",
                ), f"Dados para link de visualização não reconhecidos: {search_function}, {search_params}"
                if search_function == "OpenPopUpVer":
                    # params: ['frmExibirArquivoIPEExterno.aspx?NumeroProtocoloEntrega=66913']
                    row["url_visualizacao"] = urljoin(RAD_BASE_URL, search_params[0])
                elif search_function == "VisualizaArquivo_ITR_DFP_IAN":
                    # params: ['2', '09/03/1998', 'CONSULTA', 'FUTURETEL S.A. - EM LIQUIDAÇÃO', 'FUTURETEL', '17388',
                    #          'L']
                    sDescTPDoc, sDataEncerra, sFuncao, sRazao, sPregao, sCodCVM, sMoeda = search_params
                    # XXX: 'http://siteempresas.bovespa.com.br' vem de `$('#siteDXW').val()`, que pode mudar
                    # TODO: `sRazao` e `sPregao` usam a função JS `escape()` e aqui não estamos escapando
                    row["url_visualizacao"] = (
                        "http://siteempresas.bovespa.com.br/"
                        f"/dxw/FrDXW.asp?moeda={sMoeda}&tipo={sDescTPDoc}&data={sDataEncerra}&"
                        f"razao={sRazao}&site=C&pregao={sPregao}&ccvm={sCodCVM}"
                    )
        download_documento = tree.xpath("//i[@class='fi-download']/@onclick")[0]
        download_function, download_params = extrai_parametros(download_documento)
        assert download_function in (
            "OpenDownloadDocumentos",
            "VisualizaArquivo_ITR_DFP_IAN",
        ), f"Função de download desconhecida: {download_function}"
        if download_function == "OpenDownloadDocumentos":
            row["id"], _, row["protocolo"], row["tipo"] = download_params
            row["id"] = int(row["id"])
            row["url_download"] = urljoin(
                RAD_BASE_URL,
                f"frmDownloadDocumento.aspx?Tela=ext&"
                f"numSequencia={row['id']}&numVersao={row['versao']}&numProtocolo={row['protocolo']}&"
                f"descTipo={row['tipo']}&CodigoInstituicao=1",
            )
        elif download_function == "VisualizaArquivo_ITR_DFP_IAN":
            sDescTPDoc, sDataEncerra, sFuncao, sRazao, sPregao, sCodCVM, sMoeda = download_params
            row["id"] = None  # TODO: deveríamos preencher?
            row["protocolo"] = None  # TODO: deveríamos preencher?
            row["tipo"] = None  # TODO: deveríamos preencher? (sDescTPDoc is a number, not a string as expected)
            # XXX: 'http://siteempresas.bovespa.com.br' vem de `$('#siteDXW').val()`, que pode mudar
            # TODO: `sRazao` usa a função JS `escape()` e aqui não estamos escapando
            row["url_download"] = (
                "http://siteempresas.bovespa.com.br/"
                f"/dxw/download.asp?moeda={sMoeda}&tipo={sDescTPDoc}&data={sDataEncerra}&"
                f"razao={sRazao}&site=C&ccvm={sCodCVM}"
            )
        info_publicacao = _REGEXP_INFO_FUNCTION.findall(html)
        if info_publicacao:
            info_function, info_params = extrai_parametros(info_publicacao[0])
            assert info_function == "mostraLocaisPublicacao", f"Função de info desconhecida: {info_function}"
            row["detalhe_publicacao"] = "\n".join("|".join(line.split("@!@")) for line in info_params[1].split("#$#"))
        else:
            row["detalhe_publicacao"] = ""
        del row["campo_11"]
        del row["campo_12"]
        row = {key: value if value not in ("", "-", None) else None for key, value in row.items()}
        for key in ("categoria", "subcategoria", "situacao", "modalidade", "especie", "tipo"):
            if row[key]:
                row[key] = remove_espacos(row[key])
        return cls(**row)


class RAD:
    """Consulta e coleta dados do sistema RAD (Recebimento Automático de Documentos) da CVM.

    Comportamento e peculiaridades do backend da CVM (ENETWeb):
    - Ausência de paginação server-side: o endpoint de busca devolve todos os documentos da janela em um único payload
      de texto.
    - Limites de volume e timeout: consultas com janelas longas falham com frequência no backend (janelas de ~8,5 meses
      geram HTTP 500 constante e janelas maiores resultam em timeout de leitura). Recomenda-se fatiar o intervalo em
      janelas curtas (ex.: ~7 dias).
    - Falhas intermitentes: o backend pode responder com erro de memória no campo `msgErro` ("Exception of type
      'System.OutOfMemoryException' was thrown.") mesmo em períodos curtos. Aplicações consumidoras devem verificar o
      erro e executar retentativas.
    - Respostas vazias: quando nenhum documento é encontrado ou se o servidor responder vazio, a busca devolve lista
      vazia sem sinalização de erro, tornando indistinguível a ausência real de dados de um retorno vazio do backend.
    - Rótulos parciais no dropdown: o endpoint de categorias pode ocasionalmente retornar apenas opções agrupadoras
      caso a página da CVM venha incompleta.
    """

    # TODO: métodos deveriam ser movidos para classe CVM?
    def __init__(self, user_agent: str = USER_AGENT, proxy: str | None = None, timeout: float = 15.0) -> None:
        self.session = create_session(user_agent=user_agent, proxy=proxy)
        self.timeout = timeout
        self._empresas = self._categorias = None

    def _extract_rows(self, raw_data):
        records = raw_data.split("$&&*")
        for record in records:
            if not record.strip():
                continue
            yield DocumentoEmpresa.from_data(record)

    def empresas(self):
        url = urljoin(RAD_BASE_URL, "frmConsultaExternaCVM.aspx")
        response = self.session.get(url, timeout=self.timeout)
        response.raise_for_status()
        tree = document_fromstring(response.content.decode("utf-8"))
        fake_json_data = tree.xpath("//input[@name = 'hdnEmpresas']/@value")[0]
        result = {}
        for code, name in _REGEXP_EMPRESAS.findall(fake_json_data):
            other_code, real_name = name.split(" - ", maxsplit=1)
            assert code == f"C_{other_code}", f"Codes differs: {code}, {name}"
            result[other_code] = real_name
        return result

    def categorias(self):
        """Mapeia rótulos normalizados das categorias para os códigos internos da CVM.

        Lê o `<select id="cboCategorias">` da página de consulta e normaliza os espaços dos rótulos via
        `remove_espacos()`, assegurando compatibilidade direta com os valores de `DocumentoEmpresa.categoria`.

        Peculiaridade de códigos EST (FRE):
        - No JavaScript da CVM (`frmConsultaExternaCVM.js`), selecionar a categoria "FRE - Formulário de Referência"
          (código `EST_2`) faz o script anexar automaticamente os códigos internos `,EST_8,EST_9`. A busca filtrando
          apenas pelo rótulo FRE não inclui esses códigos adicionais. Para consultar todos os documentos sem essa
          omissão, passe `categorias=[]` em `busca()`.
        """
        url = urljoin(RAD_BASE_URL, "frmConsultaExternaCVM.aspx")
        response = self.session.get(url, timeout=self.timeout)
        response.raise_for_status()
        tree = document_fromstring(response.content.decode("utf-8"))
        options = {}
        for option in tree.xpath("//select[@id = 'cboCategorias']//option"):
            value = option.xpath(".//@value")[0]
            label = " ".join(item.strip() for item in option.xpath(".//text()") if item.strip())
            options[remove_espacos(label)] = value
        return options

    # TODO: pegar código da empresa a partir de outros dados (CNPJ, razão social)

    def busca(
        self,
        data_inicio: datetime.date,
        data_fim: datetime.date,
        categorias: list = None,
        empresas: list = None,
        hora_inicio="00:00",
        hora_fim="23:59",
    ):
        """Busca documentos disponíveis no RAD/CVM (desde março/1998).

        Semântica do parâmetro `categorias`:
        - `None` (padrão) ou `[]` (lista vazia): envia `categoria=""`, desativando o filtro de categoria no servidor. É
          o modo recomendado para obter o conjunto completo de documentos no intervalo (incluindo FRE e documentos
          omitidos por `["TODAS"]`).
        - `["TODAS"]`: apesar de aparecer na interface, esse valor descarta categorias reais (como FCA, DFP, ITR e
          Código de Governança). Evite.
        - `list[str]`: lista de rótulos exatos (conforme retornados por `categorias()`) a consultar.

        Paginação e limites do backend:
        - O servidor não possui paginação server-side: devolve todos os registros do intervalo no campo `d.dados`. A
          paginação vista na interface web é puramente client-side.
        - Janelas extensas sobrecarregam o servidor (HTTP 500 em ~8,5 meses ou timeout em janelas maiores).
          Recomenda-se segmentar as consultas em janelas curtas (ex.: 7 dias).
        """
        url = urljoin(RAD_BASE_URL, "frmConsultaExternaCVM.aspx/ListarDocumentos")
        if empresas is not None:
            if self._empresas is None:
                self._empresas = self.empresas()
            codigos_empresas = "," + ",".join(codigo for codigo, nome in self._empresas.items() if nome in empresas)
        else:
            codigos_empresas = ""

        if categorias is None:
            categorias = []
        if self._categorias is None:
            self._categorias = self.categorias()
        codigos_categorias = []
        for categoria in categorias:
            codigo = self._categorias[categoria]
            if codigo.startswith("9000"):
                codigo = int(codigo[4:])
                categoria = f"EST_{codigo}"
            else:
                codigo = int(codigo)
                categoria = f"IPE_{codigo}_-1_-1"
            codigos_categorias.append(categoria)
        categorias = ",".join(codigos_categorias)

        form_data = {
            "dataDe": data_inicio.strftime("%d/%m/%Y") if data_inicio else "",
            "dataAte": data_fim.strftime("%d/%m/%Y") if data_fim else "",
            "empresa": codigos_empresas,
            "setorAtividade": "-1",
            "categoriaEmissor": "-1",
            "situacaoEmissor": "-1",
            "tipoParticipante": "-1",
            "dataReferencia": "",
            "categoria": categorias,
            "periodo": "2",
            "horaIni": hora_inicio,
            "horaFim": hora_fim,
            "palavraChave": "",
            "ultimaDtRef": "false",
            "tipoEmpresa": "0",
            "token": "",
            "versaoCaptcha": "",
        }
        # TODO: fazer paginação?
        response = self.session.post(url, json=form_data, timeout=self.timeout)
        response.raise_for_status()
        data = response.json()
        erro = data["d"]["msgErro"]
        if erro:
            raise RuntimeError(f"Erro ao efetuar busca: {erro}")
        raw_data = data["d"]["dados"]
        return list(self._extract_rows(raw_data))


def _configura_parser_cli(parser):
    subparsers = parser.add_subparsers(dest="comando", metavar="comando", required=True)

    parser_noticias = subparsers.add_parser("noticias", help="Baixa notícias do site da CVM a partir de hoje")
    parser_noticias.add_argument(
        "data_inicial", type=parse_iso_date, help="Data de corte inicial no formato YYYY-MM-DD"
    )
    parser_noticias.add_argument("csv_filename", type=Path, help="Nome do CSV para salvar os dados")
    # TODO: deixar csv_filename opcional
    # TODO: aceitar `-` (para stdout)

    parser_informe_diario_fundo = subparsers.add_parser(
        "informe-diario-fundo", help="Baixa informes diários dos fundos para um determinado mês"
    )
    parser_informe_diario_fundo.add_argument(
        "ano_mes",
        type=parse_iso_month,
        help="Mês de referência do informe no formato YYYY-MM ou YYYY-MM-DD (dia é ignorado)",
    )
    parser_informe_diario_fundo.add_argument("csv_filename", type=Path, help="Nome do CSV para salvar os dados")
    # TODO: deixar csv_filename opcional
    # TODO: aceitar `-` (para stdout)

    parser_contas_fundos = subparsers.add_parser(
        "contas-fundos", help="Baixa descrições das contas usadas nos balancetes de fundos"
    )
    parser_contas_fundos.add_argument("csv_filename", type=Path, help="Nome do CSV para salvar os dados")
    # TODO: deixar csv_filename opcional
    # TODO: aceitar `-` (para stdout)

    parser_balancete_fundo_investimento = subparsers.add_parser(
        "balancete-fundo-investimento", help="Baixa balancetes dos fundos de investimento para um determinado mês"
    )
    parser_balancete_fundo_investimento.add_argument(
        "ano_mes",
        type=parse_iso_month,
        help="Mês de referência do balancete no formato YYYY-MM ou YYYY-MM-DD (dia é ignorado)",
    )
    parser_balancete_fundo_investimento.add_argument("csv_filename", type=Path, help="Nome do CSV para salvar os dados")
    # TODO: deixar csv_filename opcional
    # TODO: aceitar `-` (para stdout)

    parser_balancete_fundo_estruturado = subparsers.add_parser(
        "balancete-fundo-estruturado", help="Baixa balancetes dos fundos estruturados para um determinado mês"
    )
    parser_balancete_fundo_estruturado.add_argument(
        "ano_mes",
        type=parse_iso_month,
        help="Mês de referência do balancete no formato YYYY-MM ou YYYY-MM-DD (dia é ignorado)",
    )
    parser_balancete_fundo_estruturado.add_argument("csv_filename", type=Path, help="Nome do CSV para salvar os dados")
    # TODO: deixar csv_filename opcional
    # TODO: aceitar `-` (para stdout)

    parser_rad_empresas = subparsers.add_parser("rad-empresas", help="Baixa lista de empresas disponíveis no RAD")
    parser_rad_empresas.add_argument("csv_filename", type=Path, help="Nome do CSV para salvar os dados")

    parser_rad_busca = subparsers.add_parser("rad-busca", help="Busca por documentos publicados por empresas")
    parser_rad_busca.add_argument(
        "-e",
        "--empresa",
        type=str,
        action="append",
        help="Nome de empresa para filtrar. Precisa ser o mesmo nome retornado por rad-empresas",
    )
    parser_rad_busca.add_argument(
        "-i",
        "--inicio",
        "--data-inicial",
        metavar="data",
        type=parse_iso_date,
        help="Data mínima de publicação do documento no formato YYYY-MM-DD",
    )
    parser_rad_busca.add_argument(
        "-f",
        "--fim",
        "--data-final",
        metavar="data",
        type=parse_iso_date,
        help="Data máxima de publicação do documento no formato YYYY-MM-DD",
    )
    parser_rad_busca.add_argument("csv_filename", type=Path, help="Nome do CSV para salvar os dados")
    # TODO: deixar csv_filename opcional
    # TODO: aceitar `-` (para stdout)


def main(args):
    comando = args.comando

    if comando == "noticias":
        csv_filename = args.csv_filename
        csv_filename.parent.mkdir(parents=True, exist_ok=True)
        data_inicial = args.data_inicial

        cvm = CVM()
        with csv_filename.open(mode="w") as csv_fobj:
            writer = None
            for noticia in cvm.noticias():
                if noticia.data < data_inicial:
                    break
                row = noticia.serialize()
                if writer is None:
                    writer = csv.DictWriter(csv_fobj, fieldnames=list(row.keys()))
                    writer.writeheader()
                writer.writerow(row)

    elif comando == "rad-empresas":
        csv_filename = args.csv_filename
        csv_filename.parent.mkdir(parents=True, exist_ok=True)

        rad = RAD()
        with csv_filename.open(mode="w") as csv_fobj:
            writer = None
            for key, value in rad.empresas().items():
                row = {"codigo": key, "nome": value}
                if writer is None:
                    writer = csv.DictWriter(csv_fobj, fieldnames=list(row.keys()))
                    writer.writeheader()
                writer.writerow(row)

    elif comando == "rad-busca":
        csv_filename = args.csv_filename
        csv_filename.parent.mkdir(parents=True, exist_ok=True)
        empresas = args.empresa
        inicio = args.inicio
        fim = args.fim

        rad = RAD()
        with csv_filename.open(mode="w") as csv_fobj:
            writer = None
            for documento in rad.busca(data_inicio=inicio, data_fim=fim, empresas=empresas):
                row = documento.serialize()
                if writer is None:
                    writer = csv.DictWriter(csv_fobj, fieldnames=list(row.keys()))
                    writer.writeheader()
                writer.writerow(row)

    elif comando == "informe-diario-fundo":
        ano_mes = args.ano_mes
        csv_filename = args.csv_filename
        csv_filename.parent.mkdir(parents=True, exist_ok=True)

        cvm = CVM()
        with csv_filename.open(mode="w") as csv_fobj:
            writer = None
            for informe in cvm.informe_diario_fundo(ano_mes):
                row = informe.serialize()
                if writer is None:
                    writer = csv.DictWriter(csv_fobj, fieldnames=list(row.keys()))
                    writer.writeheader()
                writer.writerow(row)

    elif comando == "contas-fundos":
        csv_filename = args.csv_filename
        csv_filename.parent.mkdir(parents=True, exist_ok=True)

        cvm = CVM()
        with csv_filename.open(mode="w") as csv_fobj:
            writer = None
            for item in cvm.contas_fundos():
                row = item.serialize()
                if writer is None:
                    writer = csv.DictWriter(csv_fobj, fieldnames=list(row.keys()))
                    writer.writeheader()
                writer.writerow(row)

    elif comando == "balancete-fundo-investimento":
        ano_mes = args.ano_mes
        csv_filename = args.csv_filename
        csv_filename.parent.mkdir(parents=True, exist_ok=True)

        cvm = CVM()
        with csv_filename.open(mode="w") as csv_fobj:
            writer = None
            for item in cvm.balancete_fundo_investimento(ano_mes):
                row = item.serialize()
                if writer is None:
                    writer = csv.DictWriter(csv_fobj, fieldnames=list(row.keys()))
                    writer.writeheader()
                writer.writerow(row)

    elif comando == "balancete-fundo-estruturado":
        ano_mes = args.ano_mes
        csv_filename = args.csv_filename
        csv_filename.parent.mkdir(parents=True, exist_ok=True)

        cvm = CVM()
        with csv_filename.open(mode="w") as csv_fobj:
            writer = None
            for item in cvm.balancete_fundo_estruturado(ano_mes):
                row = item.serialize()
                if writer is None:
                    writer = csv.DictWriter(csv_fobj, fieldnames=list(row.keys()))
                    writer.writeheader()
                writer.writerow(row)

    else:
        return 100
    return 0


# TODO: adicionar ITR (Informe Trimestral de Resultados)
# TODO: adicionar Carteira dos fundos (CDA - Composição e Diversificação das Aplicações)
#       <https://dados.cvm.gov.br/dataset/fi-doc-cda>
#       <https://cvmweb.cvm.gov.br/SWB/Sistemas/SCW/PadroesXML/PadraoXMLCDANetV4.aspx>
# TODO: adicionar Valores Mobiliários Negociados e Detidos
#       Pegar de <https://dados.cvm.gov.br/dataset/cia_aberta-doc-vlmo> /
#       <https://dados.cvm.gov.br/dados/CIA_ABERTA/DOC/VLMO/DADOS/> ou RAD?


if __name__ == "__main__":
    import argparse
    import sys

    parser = argparse.ArgumentParser(description=_DESCRICAO_CLI)
    _configura_parser_cli(parser)
    args = parser.parse_args()
    sys.exit(main(args))
