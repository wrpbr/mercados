import base64
import datetime
import io
import zipfile
from decimal import Decimal
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from mercados.b3 import B3, NegociacaoBalcao, NegociacaoBolsa
from mercados.utils import BRT

DATA_PATH = Path(__file__).parent / "data"
# Linhas fictícias (papéis, emissores e valores inventados) no layout dos arquivos que a B3 publicou em 2026-12-04
COTAHIST_AMOSTRA = DATA_PATH / "cotahist-d04122026-amostra.txt"
BALCAO_AMOSTRA = DATA_PATH / "negociacao-balcao-04122026-amostra.txt"


def cria_zip(arquivos: dict[str, bytes]) -> io.BytesIO:
    fobj = io.BytesIO()
    with zipfile.ZipFile(fobj, mode="w") as zf:
        for nome, conteudo in arquivos.items():
            zf.writestr(nome, conteudo)
    fobj.seek(0)
    return fobj


def cria_b3_sem_rede() -> B3:
    """Cria um `B3` sem executar o construtor (que faz uma requisição) e com a sessão HTTP substituída"""
    b3 = B3.__new__(B3)
    b3.session = MagicMock()
    b3.timeout = 15.0
    return b3


def test_url_negociacao_bolsa() -> None:
    data = datetime.date(2026, 12, 4)
    assert (
        B3.url_negociacao_bolsa("dia", data)
        == "https://bvmf.bmfbovespa.com.br/InstDados/SerHist/COTAHIST_D04122026.ZIP"
    )
    assert (
        B3.url_negociacao_bolsa("mês", data) == "https://bvmf.bmfbovespa.com.br/InstDados/SerHist/COTAHIST_M122026.ZIP"
    )
    assert B3.url_negociacao_bolsa("ano", data) == "https://bvmf.bmfbovespa.com.br/InstDados/SerHist/COTAHIST_A2026.ZIP"


def test_url_negociacao_bolsa_frequencia_desconhecida() -> None:
    with pytest.raises(ValueError, match="Frequência desconhecida"):
        B3.url_negociacao_bolsa("semana", datetime.date(2026, 12, 4))


def test_le_zip_negociacao_bolsa() -> None:
    zip_fobj = cria_zip({"COTAHIST_D04122026.TXT": COTAHIST_AMOSTRA.read_bytes()})
    negociacoes = list(B3.le_zip_negociacao_bolsa(zip_fobj))

    # O cabeçalho (tipo 00) e o rodapé (tipo 99) não são registros de cotação
    assert len(negociacoes) == 10
    por_codigo = {negociacao.codigo_negociacao: negociacao for negociacao in negociacoes}
    assert len(por_codigo) == 10

    # Mercado à vista: sem prazo, sem vencimento e sem preço de exercício
    assert por_codigo["FICT3"] == NegociacaoBolsa(
        quantidade=56_700,
        pontos_strike=None,
        data=datetime.date(2026, 12, 4),
        data_vencimento=None,
        negociacoes=1_234,
        lote=1,
        indice_correcao=0,
        distribuicao=101,
        codigo_bdi=2,
        codigo_tipo_mercado=10,
        prazo_termo=None,
        codigo_isin="BRFICTACNOR1",
        codigo_negociacao="FICT3",
        moeda="R$",
        nome_pregao="FICTICIA",
        tipo_papel="ON      NM",
        preco_abertura=Decimal("10.00"),
        preco_maximo=Decimal("10.50"),
        preco_minimo=Decimal("9.90"),
        preco_medio=Decimal("10.20"),
        preco_ultimo=Decimal("10.40"),
        preco_melhor_oferta_compra=Decimal("10.39"),
        preco_melhor_oferta_venda=Decimal("10.41"),
        volume=Decimal("578340.00"),
        preco_execucao=Decimal("0.00"),
    )

    # Mercado a termo: o prazo em dias diferencia negociações do mesmo código no mesmo dia
    termo = por_codigo["FICT3T"]
    assert termo.codigo_tipo_mercado == 30
    assert termo.prazo_termo == 360
    assert termo.preco_ultimo == Decimal("10.46")
    assert termo.volume == Decimal("5227.50")

    # Opção de compra: vencimento e preço de exercício preenchidos, prazo zerado
    opcao = por_codigo["FICTL120"]
    assert opcao.codigo_tipo_mercado == 70
    assert opcao.prazo_termo == 0
    assert opcao.data_vencimento == datetime.date(2026, 12, 18)
    assert opcao.preco_execucao == Decimal("12.00")
    assert opcao.quantidade == 3_100

    # Opção sobre índice: lote de cotação e preço de exercício em pontos
    indice = por_codigo["INDFX171E1E"]
    assert indice.lote == 100
    assert indice.pontos_strike == 171_000_000_000


def test_le_zip_negociacao_bolsa_aceita_caminho(tmp_path: Path) -> None:
    caminho = tmp_path / "COTAHIST_D04122026.ZIP"
    caminho.write_bytes(cria_zip({"COTAHIST_D04122026.TXT": COTAHIST_AMOSTRA.read_bytes()}).getvalue())
    assert len(list(B3.le_zip_negociacao_bolsa(caminho))) == 10


def test_le_zip_negociacao_bolsa_mais_de_um_arquivo() -> None:
    zip_fobj = cria_zip({"A.TXT": b"", "B.TXT": b""})
    with pytest.raises(RuntimeError, match="Esperado apenas um arquivo"):
        list(B3.le_zip_negociacao_bolsa(zip_fobj))


@pytest.mark.parametrize("codificacao", ["iso-8859-1", "utf-8"])
def test_le_zip_negociacao_bolsa_nome_com_acento(codificacao: str) -> None:
    # O arquivo é ISO-8859-1, mas a B3 já publicou caractere acentuado em UTF-8 (pregão de 2026-10-22): o caractere
    # ocupa 2 bytes e a linha fica 1 byte maior que o layout
    sem_acento = b"FICT3       010FICTICIA    "
    amostra = COTAHIST_AMOSTRA.read_bytes()
    assert amostra.count(sem_acento) == 1
    conteudo = amostra.replace(sem_acento, "FICT3       010FICTÍCIA    ".encode(codificacao))
    negociacoes = list(B3.le_zip_negociacao_bolsa(cria_zip({"COTAHIST_D04122026.TXT": conteudo})))

    assert len(negociacoes) == 10
    por_codigo = {negociacao.codigo_negociacao: negociacao for negociacao in negociacoes}
    assert por_codigo["FICT3"].nome_pregao == "FICTÍCIA"
    # Os campos depois do nome continuam nas posições do layout
    assert por_codigo["FICT3"].tipo_papel == "ON      NM"
    assert por_codigo["FICT3"].preco_ultimo == Decimal("10.40")
    assert por_codigo["FICT3"].codigo_isin == "BRFICTACNOR1"
    assert por_codigo["FICT3"].distribuicao == 101


def test_le_zip_negociacao_bolsa_linha_fora_do_layout() -> None:
    completa = b"FICT4       010"
    amostra = COTAHIST_AMOSTRA.read_bytes()
    assert amostra.count(completa) == 1
    conteudo = amostra.replace(completa, b"FICT4      010")  # Um caractere a menos no segundo registro
    with pytest.raises(ValueError, match="Linha 3 do arquivo de cotações com 244 caracteres"):
        list(B3.le_zip_negociacao_bolsa(cria_zip({"COTAHIST_D04122026.TXT": conteudo})))


@pytest.mark.parametrize(
    "status_code, conteudo",
    [
        (404, b"<html></html>"),  # Em 2026 a B3 responde HTTP 404 com uma página HTML
        (200, b""),  # Resposta antiga para dia sem pregão: arquivo vazio
    ],
)
def test_negociacao_bolsa_sem_pregao_levanta_erro(status_code: int, conteudo: bytes) -> None:
    b3 = cria_b3_sem_rede()
    b3.session.get.return_value = MagicMock(status_code=status_code, content=conteudo)
    with pytest.raises(ValueError, match="não possui arquivo de cotação"):
        list(b3.negociacao_bolsa("dia", datetime.date(2026, 12, 6)))


def test_negociacao_bolsa_baixa_e_le() -> None:
    b3 = cria_b3_sem_rede()
    conteudo = cria_zip({"COTAHIST_D04122026.TXT": COTAHIST_AMOSTRA.read_bytes()}).getvalue()
    b3.session.get.return_value = MagicMock(status_code=200, content=conteudo)
    negociacoes = list(b3.negociacao_bolsa("dia", datetime.date(2026, 12, 4)))
    assert len(negociacoes) == 10
    assert b3.session.get.call_args.args == ("https://bvmf.bmfbovespa.com.br/InstDados/SerHist/COTAHIST_D04122026.ZIP",)


def test_url_negociacao_balcao() -> None:
    assert B3.url_negociacao_balcao(datetime.date(2026, 12, 4)) == (
        "https://bvmf.bmfbovespa.com.br/NegociosRealizados/Registro/DownloadArquivoDiretorio?data=04-12-2026"
    )


def test_le_negociacao_balcao() -> None:
    fobj = io.BytesIO(base64.b64encode(BALCAO_AMOSTRA.read_bytes()))
    negocios = list(B3.le_negociacao_balcao(fobj))

    # A primeira linha (data e hora da última atualização) e o cabeçalho não são negócios
    assert len(negocios) == 8
    por_codigo = {negocio.codigo: negocio for negocio in negocios}
    assert len(por_codigo) == 8

    assert negocios[0] == NegociacaoBalcao(
        codigo="#1000000001",
        codigo_if="26A0000001",
        instrumento="CRI",
        datahora=datetime.datetime(2026, 12, 4, 18, 30, 15, tzinfo=BRT),
        quantidade=Decimal("1500"),
        preco=Decimal("1000.12345600"),
        volume=Decimal("1500185.18"),
        origem="Pre-registro - Voice",
        codigo_isin="BRFICTCRI001",
        data_liquidacao=datetime.date(2026, 12, 7),
        emissor="SECURITIZADORA FICTICIA S.A.",
        situacao="Confirmado",
        taxa=Decimal("0.3500"),
    )

    # Negócio cancelado continua no arquivo, com a situação marcada
    assert por_codigo["#1000000005"].situacao == "Cancelado"
    assert por_codigo["#1000000005"].taxa == Decimal("9.8765")
    # Quantidade fracionada e campos que a fonte deixa vazios
    assert por_codigo["#1000000007"].quantidade == Decimal("1234.5678901")
    assert por_codigo["#1000000007"].emissor == ""
    assert por_codigo["#1000000007"].taxa is None
    assert por_codigo["#2026120400000002"].codigo_isin == ""


def test_le_negociacao_balcao_aceita_caminho(tmp_path: Path) -> None:
    caminho = tmp_path / "negociacao-balcao.b64"
    caminho.write_bytes(base64.b64encode(BALCAO_AMOSTRA.read_bytes()))
    assert len(list(B3.le_negociacao_balcao(caminho))) == 8


def test_le_negociacao_balcao_arquivo_vazio() -> None:
    # Data sem negócios (fim de semana, por exemplo): a B3 responde HTTP 200 com corpo vazio
    assert list(B3.le_negociacao_balcao(io.BytesIO(b""))) == []


def test_negociacao_balcao_baixa_e_le() -> None:
    b3 = cria_b3_sem_rede()
    conteudo = base64.b64encode(BALCAO_AMOSTRA.read_bytes())
    b3.session.request.return_value = MagicMock(status_code=200, content=conteudo)
    negocios = list(b3.negociacao_balcao(datetime.date(2026, 12, 4)))
    assert len(negocios) == 8
    assert b3.session.request.call_args.args == (
        "GET",
        "https://bvmf.bmfbovespa.com.br/NegociosRealizados/Registro/DownloadArquivoDiretorio?data=04-12-2026",
    )


def test_requisicoes_verificam_o_certificado_do_servidor() -> None:
    b3 = cria_b3_sem_rede()
    b3.session.request.return_value = MagicMock(status_code=200, text="")
    b3.session.get.return_value = MagicMock(status_code=404, content=b"")

    b3.request("https://sistemaswebb3-listados.b3.com.br/exemplo", decode_json=False)
    assert b3.session.request.call_args.kwargs["verify"] is True

    with pytest.raises(ValueError, match="não possui arquivo de cotação"):
        list(b3.negociacao_bolsa("dia", datetime.date(2026, 12, 6)))
    # Sem o argumento `verify`, o `requests` verifica o certificado
    assert b3.session.get.call_args.kwargs.get("verify", True) is True
