import datetime
import io
import zipfile
from decimal import Decimal
from pathlib import Path

import pytest

from mercados.cvm import CVM, InformeDiarioFundo

# Amostra real do arquivo de dezembro de 2026, com os bytes iguais aos publicados pela CVM
INFORME_AMOSTRA = Path(__file__).parent / "data" / "inf_diario_fi_202612-amostra.txt"
INFORME_ANTIGO_AMOSTRA = Path(__file__).parent / "data" / "inf_diario_fi_202101-amostra.txt"


def cria_zip(arquivos: dict[str, bytes]) -> io.BytesIO:
    fobj = io.BytesIO()
    with zipfile.ZipFile(fobj, mode="w") as zf:
        for nome, conteudo in arquivos.items():
            zf.writestr(nome, conteudo)
    fobj.seek(0)
    return fobj


def test_url_informe_diario_fundo() -> None:
    assert CVM.url_informe_diario_fundo("2026-12") == (
        "https://dados.cvm.gov.br/dados/FI/DOC/INF_DIARIO/DADOS/inf_diario_fi_202612.zip"
    )
    assert CVM.url_informe_diario_fundo(datetime.date(2020, 5, 1)) == (
        "https://dados.cvm.gov.br/dados/FI/DOC/INF_DIARIO/DADOS/HIST/inf_diario_fi_2020.zip"
    )


def test_le_zip_informe_diario_fundo() -> None:
    zip_fobj = cria_zip({"inf_diario_fi_202612.csv": INFORME_AMOSTRA.read_bytes()})
    informes = list(CVM.le_zip_informe_diario_fundo(zip_fobj, "2026-12"))

    assert len(informes) == 6
    assert informes[0] == InformeDiarioFundo(
        fundo_cnpj="00017024000153",
        data_competencia=datetime.date(2026, 12, 1),
        valor_captado=Decimal("0.00"),
        valor_resgatado=Decimal("0.00"),
        patrimonio_liquido=Decimal("1234423.04"),
        valor_cota=Decimal("45.685915400000"),
        valor_carteira=Decimal("1142139.60"),
        fundo_tipo="CLASSES - FIF",
        cotistas=1,
        codigo_subclasse=None,
    )
    assert [informe.fundo_tipo for informe in informes[:3]] == ["CLASSES - FIF", "CLASSE FIF/FAPI", "FI"]

    # Patrimônio, cota e carteira podem ser negativos
    negativo = informes[5]
    assert negativo.fundo_cnpj == "09613232000190"
    assert negativo.patrimonio_liquido == Decimal("-19099951.36")
    assert negativo.valor_cota == Decimal("-1.059446590000")
    assert negativo.valor_carteira == Decimal("-18680206.29")


def test_le_zip_informe_diario_fundo_diferencia_subclasses() -> None:
    zip_fobj = cria_zip({"inf_diario_fi_202612.csv": INFORME_AMOSTRA.read_bytes()})
    informes = [
        informe
        for informe in CVM.le_zip_informe_diario_fundo(zip_fobj, datetime.date(2026, 12, 1))
        if informe.fundo_cnpj == "00832435000100"
    ]

    # A mesma classe tem dois informes na mesma data: só a subclasse os diferencia
    assert [informe.data_competencia for informe in informes] == [datetime.date(2026, 12, 1)] * 2
    assert [informe.codigo_subclasse for informe in informes] == ["CFKON1794851758", "GHCFY1794851302"]
    assert [informe.cotistas for informe in informes] == [288, 185]
    assert [informe.patrimonio_liquido for informe in informes] == [
        Decimal("4891832275.22"),
        Decimal("4729067846.03"),
    ]


def test_le_zip_informe_diario_fundo_formato_antigo_sem_subclasse() -> None:
    # Amostra real de janeiro de 2021: sem `ID_SUBCLASSE` e sem o sufixo `_CLASSE` nos nomes das colunas
    zip_fobj = cria_zip({"inf_diario_fi_202101.csv": INFORME_ANTIGO_AMOSTRA.read_bytes()})
    informes = list(CVM.le_zip_informe_diario_fundo(zip_fobj, "2021-01"))

    assert informes == [
        InformeDiarioFundo(
            fundo_cnpj="00017024000153",
            data_competencia=datetime.date(2021, 1, 4),
            valor_captado=Decimal("0.00"),
            valor_resgatado=Decimal("0.00"),
            patrimonio_liquido=Decimal("1095773.57"),
            valor_cota=Decimal("27.503335800000"),
            valor_carteira=Decimal("1097664.87"),
            fundo_tipo="FI",
            cotistas=1,
            codigo_subclasse=None,
        ),
        InformeDiarioFundo(
            fundo_cnpj="00017024000153",
            data_competencia=datetime.date(2021, 1, 5),
            valor_captado=Decimal("0.00"),
            valor_resgatado=Decimal("0.00"),
            patrimonio_liquido=Decimal("1095778.31"),
            valor_cota=Decimal("27.503454700000"),
            valor_carteira=Decimal("1097742.61"),
            fundo_tipo="FI",
            cotistas=1,
            codigo_subclasse=None,
        ),
    ]
    assert list(informes[0].serialize())[-1] == "codigo_subclasse"


def test_le_zip_informe_diario_fundo_zip_anual_escolhe_o_mes() -> None:
    conteudo = INFORME_AMOSTRA.read_bytes()
    linhas = conteudo.splitlines(keepends=True)
    zip_fobj = cria_zip(
        {
            "inf_diario_fi_202011.csv": linhas[0] + linhas[1],
            "inf_diario_fi_202012.csv": linhas[0] + linhas[2] + linhas[3],
        }
    )
    informes = list(CVM.le_zip_informe_diario_fundo(zip_fobj, "2020-12"))
    assert [informe.fundo_cnpj for informe in informes] == ["02010153000145", "20692267000102"]


def test_le_zip_informe_diario_fundo_mes_ausente_no_zip() -> None:
    zip_fobj = cria_zip({"inf_diario_fi_202011.csv": b"", "inf_diario_fi_202012.csv": b""})
    with pytest.raises(RuntimeError, match="CSV de informe mensal não encontrado"):
        list(CVM.le_zip_informe_diario_fundo(zip_fobj, "2020-10"))
