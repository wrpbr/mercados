import datetime
import io
from decimal import Decimal
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from mercados.stn import Tesouro, TituloRendaFixa

# Amostra real de 2026-12-04, com os bytes iguais aos publicados pelo Tesouro Transparente
TITULOS_AMOSTRA = Path(__file__).parent / "data" / "precotaxatesourodireto-amostra.txt"


def test_le_csv_historico_titulos() -> None:
    with TITULOS_AMOSTRA.open(encoding="ascii", newline="") as fobj:
        titulos = list(Tesouro.le_csv_historico_titulos(fobj))

    assert len(titulos) == 8
    assert titulos[0] == TituloRendaFixa(
        data=datetime.date(2026, 12, 4),
        nome="Tesouro Selic",
        indexador="Selic",
        vencimento=datetime.date(2031, 3, 1),
        taxa_compra=Decimal("0.12"),
        taxa_venda=Decimal("0.13"),
        preco=Decimal("20326.46"),
        preco_compra=Decimal("20345.49"),
        preco_venda=Decimal("20326.46"),
    )
    # Os registros saem na ordem do arquivo, com o indexador definido pelo nome do título
    assert [(titulo.nome, titulo.indexador) for titulo in titulos] == [
        ("Tesouro Selic", "Selic"),
        ("Tesouro Prefixado", "Pré-fixado"),
        ("Tesouro IPCA+ com Juros Semestrais", "IPCA"),
        ("Tesouro IPCA+", "IPCA"),
        ("Tesouro IGPM+ com Juros Semestrais", "IGPM"),
        ("Tesouro Prefixado com Juros Semestrais", "Pré-fixado"),
        ("Tesouro Renda+ Aposentadoria Extra", "IPCA"),
        ("Tesouro Educa+", "IPCA"),
    ]


def test_le_csv_historico_titulos_nao_le_tudo_de_uma_vez() -> None:
    with TITULOS_AMOSTRA.open(encoding="ascii", newline="") as fobj:
        leitor = Tesouro.le_csv_historico_titulos(fobj)
        primeiro = next(leitor)
        assert primeiro.nome == "Tesouro Selic"
        # Só o cabeçalho e as primeiras linhas foram consumidos: o restante do arquivo ainda não foi lido
        assert fobj.read() != ""


def test_titulo_com_indexador_desconhecido_mostra_o_nome() -> None:
    # Mesma linha real do "Tesouro Selic", com um nome de título que a biblioteca não conhece
    linhas = TITULOS_AMOSTRA.read_text(encoding="ascii").splitlines(keepends=True)
    csv_data = linhas[0] + linhas[1].replace("Tesouro Selic", "Tesouro Novo")
    with pytest.raises(ValueError, match="'Tesouro Novo'"):
        list(Tesouro.le_csv_historico_titulos(io.StringIO(csv_data)))


def test_historico_titulos_baixa_le_e_ordena() -> None:
    tesouro = Tesouro()
    conteudo = TITULOS_AMOSTRA.read_bytes()
    tesouro.session = MagicMock()
    tesouro.session.get.return_value = MagicMock(content=conteudo, apparent_encoding="ascii")
    titulos = tesouro.historico_titulos()

    assert tesouro.session.get.call_args.args == (Tesouro.url_historico_titulos(),)
    assert len(titulos) == 8
    # Mesma data para todos: a ordem é pelo ano de vencimento e pelo nome, do maior para o menor
    assert [titulo.vencimento.year for titulo in titulos] == sorted(
        (titulo.vencimento.year for titulo in titulos), reverse=True
    )
    assert titulos[0].nome == "Tesouro Renda+ Aposentadoria Extra"
