import datetime
from decimal import Decimal
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from mercados.bcb import BancoCentral, Taxa

# Resposta real da série 433 (IPCA) pedida em 2026-12-06 com início em 2025-01-01, com os bytes iguais aos da API
SERIE_AMOSTRA = Path(__file__).parent / "data" / "bcdata-sgs-433-amostra.json"
# Resposta real (HTTP 406) ao pedido de uma série diária sem data de início
RECUSA_AMOSTRA = Path(__file__).parent / "data" / "bcdata-sgs-recusa-amostra.json"


def test_url_serie_temporal() -> None:
    assert BancoCentral.url_serie_temporal(433) == (
        "https://api.bcb.gov.br/dados/serie/bcdata.sgs.433/dados?formato=json"
    )
    assert BancoCentral.url_serie_temporal("Selic meta", inicio=datetime.date(2025, 1, 1), fim="2026-12-06") == (
        "https://api.bcb.gov.br/dados/serie/bcdata.sgs.432/dados"
        "?formato=json&dataInicial=01/01/2025&dataFinal=06/12/2026"
    )


def test_url_serie_temporal_nome_desconhecido() -> None:
    with pytest.raises(ValueError, match="Nome de série não encontrado"):
        BancoCentral.url_serie_temporal("Série que não existe")


def test_le_json_serie_temporal() -> None:
    taxas = list(BancoCentral.le_json_serie_temporal(SERIE_AMOSTRA))

    assert len(taxas) == 22
    assert taxas[0] == Taxa(data=datetime.date(2025, 1, 1), valor=Decimal("0.16"))
    assert taxas[-1] == Taxa(data=datetime.date(2026, 10, 1), valor=Decimal("0.14"))
    # Os registros saem na ordem do arquivo e o valor pode ser negativo
    assert [taxa.data for taxa in taxas] == sorted(taxa.data for taxa in taxas)
    assert Taxa(data=datetime.date(2026, 8, 1), valor=Decimal("-0.32")) in taxas

    with SERIE_AMOSTRA.open(mode="rb") as fobj:
        assert list(BancoCentral.le_json_serie_temporal(fobj)) == taxas


def test_le_json_serie_temporal_resposta_de_recusa() -> None:
    with pytest.raises(ValueError, match="janela de consulta"):
        list(BancoCentral.le_json_serie_temporal(RECUSA_AMOSTRA))


def test_serie_temporal_baixa_e_le() -> None:
    bc = BancoCentral()
    bc.session = MagicMock()
    bc.session.get.return_value = MagicMock(ok=True, content=SERIE_AMOSTRA.read_bytes())
    taxas = bc.serie_temporal("IPCA", inicio="2025-01-01")

    assert bc.session.get.call_args.args == (
        "https://api.bcb.gov.br/dados/serie/bcdata.sgs.433/dados?formato=json&dataInicial=01/01/2025",
    )
    assert taxas == list(BancoCentral.le_json_serie_temporal(SERIE_AMOSTRA))
