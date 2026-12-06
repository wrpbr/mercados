import dataclasses
import datetime
import io
import zipfile
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from mercados.cvm import CVM, CompanhiaAberta, DocumentoCompanhiaAberta

# Amostras reais dos arquivos de 2026-12-06, com os bytes iguais aos publicados pela CVM. No cadastro, o nome, o
# endereço, os telefones e o e-mail do responsável e o e-mail da companhia foram trocados por valores fictícios.
CADASTRO_AMOSTRA = Path(__file__).parent / "data" / "cad_cia_aberta-amostra.txt"
DOCUMENTOS_AMOSTRA = Path(__file__).parent / "data" / "ipe_cia_aberta_2026-amostra.txt"


def cria_zip(arquivos: dict[str, bytes]) -> io.BytesIO:
    fobj = io.BytesIO()
    with zipfile.ZipFile(fobj, mode="w") as zf:
        for nome, conteudo in arquivos.items():
            zf.writestr(nome, conteudo)
    fobj.seek(0)
    return fobj


def test_urls_companhias_abertas() -> None:
    assert CVM.url_cadastro_companhias_abertas() == (
        "https://dados.cvm.gov.br/dados/CIA_ABERTA/CAD/DADOS/cad_cia_aberta.csv"
    )
    assert CVM.url_documentos_companhias_abertas(2026) == (
        "https://dados.cvm.gov.br/dados/CIA_ABERTA/DOC/IPE/DADOS/ipe_cia_aberta_2026.zip"
    )


def test_le_csv_cadastro_companhias_abertas() -> None:
    companhias = list(CVM.le_csv_cadastro_companhias_abertas(CADASTRO_AMOSTRA))

    assert len(companhias) == 6
    assert companhias[0] == CompanhiaAberta(
        cnpj="33000167000101",
        denominacao_social="PETRÓLEO BRASILEIRO S.A. - PETROBRAS",
        denominacao_comercial="PETROBRAS",
        data_registro=datetime.date(1977, 7, 20),
        data_constituicao=datetime.date(1953, 10, 3),
        data_cancelamento=None,
        motivo_cancelamento=None,
        situacao="ATIVO",
        data_inicio_situacao=datetime.date(1977, 7, 20),
        codigo_cvm=9512,
        setor_atividade="Petróleo e Gás",
        tipo_mercado="BALCÃO ORGANIZADO",
        categoria_registro="Categoria A",
        data_inicio_categoria=datetime.date(2010, 1, 1),
        situacao_emissor="FASE OPERACIONAL",
        data_inicio_situacao_emissor=datetime.date(1977, 7, 20),
        controle_acionario="ESTATAL HOLDING",
        tipo_endereco="SEDE",
        logradouro="Av. República do Chile, nº 65",
        complemento="24º andar",
        bairro="Centro",
        municipio="RIO DE JANEIRO",
        uf="RJ",
        pais="BRASIL",
        cep="20031170",
        ddd_telefone="21",
        telefone="32241510",
        ddd_fax="21",
        fax="32246055",
        email="ri@exemplo.com.br",
        tipo_responsavel="DIRETOR DE RELAÇÕES COM INVESTIDORES",
        responsavel="RESPONSAVEL FICTICIO",
        data_inicio_responsavel=datetime.date(2024, 7, 16),
        logradouro_responsavel="RUA FICTICIA, 100",
        complemento_responsavel="SALA 1",
        bairro_responsavel="CENTRO",
        municipio_responsavel="RIO DE JANEIRO",
        uf_responsavel="RJ",
        pais_responsavel=None,
        cep_responsavel="01001000",
        ddd_telefone_responsavel="11",
        telefone_responsavel="30000000",
        ddd_fax_responsavel=None,
        fax_responsavel=None,
        email_responsavel="responsavel@exemplo.com.br",
        auditor_cnpj="57755217000129",
        auditor="KPMG AUDITORES INDEPENDENTES LTDA.",
    )
    # A mesma companhia tem uma linha por tipo de mercado: só esse campo muda
    assert companhias[1] == dataclasses.replace(companhias[0], tipo_mercado="BOLSA")

    cancelada = companhias[2]
    assert (cancelada.codigo_cvm, cancelada.situacao, cancelada.tipo_mercado) == (132, "CANCELADA", None)
    assert cancelada.data_cancelamento == datetime.date(2005, 8, 9)
    assert cancelada.motivo_cancelamento == "CANCELAMENTO DE OFÍCIO C/BASE INSTR. CVM 287/98"
    assert (cancelada.data_constituicao, cancelada.categoria_registro, cancelada.situacao_emissor) == (None, None, None)
    assert (cancelada.auditor_cnpj, cancelada.auditor, cancelada.email) == (None, None, None)

    em_recuperacao = companhias[3]
    assert em_recuperacao.situacao_emissor == "EM RECUPERAÇÃO JUDICIAL OU EQUIVALENTE"
    assert em_recuperacao.data_inicio_situacao_emissor == datetime.date(2024, 9, 18)

    # As aspas fazem parte do texto e o CEP sai como publicado (o arquivo não traz o zero à esquerda)
    assert companhias[4].logradouro == 'Praça Comendador Peixoto, 117, sala "I", Centro'
    assert (companhias[5].cep, companhias[5].pais, companhias[5].controle_acionario) == (
        "4551903",
        "EGITO",
        "ESTRANGEIRO",
    )


def test_le_csv_cadastro_companhias_abertas_nao_fecha_o_arquivo_recebido() -> None:
    with CADASTRO_AMOSTRA.open(mode="rb") as fobj:
        companhias = list(CVM.le_csv_cadastro_companhias_abertas(fobj))
        assert not fobj.closed
    assert companhias == list(CVM.le_csv_cadastro_companhias_abertas(str(CADASTRO_AMOSTRA)))


def test_le_csv_cadastro_companhias_abertas_campo_que_comeca_com_aspas() -> None:
    conteudo = CADASTRO_AMOSTRA.read_bytes().replace(b";PETROBRAS;", b';"PETRO" BRAS;', 1)
    companhia = next(CVM.le_csv_cadastro_companhias_abertas(io.BytesIO(conteudo)))
    assert companhia.denominacao_comercial == '"PETRO" BRAS'
    assert companhia.codigo_cvm == 9512


def test_le_csv_cadastro_companhias_abertas_cabecalho_inesperado() -> None:
    conteudo = CADASTRO_AMOSTRA.read_bytes().replace(b"CD_CVM;", b"CD_CVM;COLUNA_NOVA;", 1)
    with pytest.raises(ValueError, match="Cabeçalho inesperado"):
        list(CVM.le_csv_cadastro_companhias_abertas(io.BytesIO(conteudo)))


def test_le_csv_cadastro_companhias_abertas_linha_com_campo_a_mais() -> None:
    conteudo = CADASTRO_AMOSTRA.read_bytes().replace(b";PETROBRAS;", b";PETRO;BRAS;", 1)
    with pytest.raises(ValueError, match="Linha 2 do CSV tem 48 campos"):
        list(CVM.le_csv_cadastro_companhias_abertas(io.BytesIO(conteudo)))


def test_le_csv_cadastro_companhias_abertas_valor_que_nao_converte() -> None:
    conteudo = CADASTRO_AMOSTRA.read_bytes().replace(b";9512;", b";95A2;", 1)
    with pytest.raises(ValueError, match="Linha 2 do CSV não pode ser convertida"):
        list(CVM.le_csv_cadastro_companhias_abertas(io.BytesIO(conteudo)))


def test_cadastro_companhias_abertas_baixa_e_le() -> None:
    cvm = CVM()
    cvm.session = MagicMock()
    cvm.session.get.return_value = MagicMock(content=CADASTRO_AMOSTRA.read_bytes())
    companhias = list(cvm.cadastro_companhias_abertas())

    assert cvm.session.get.call_args.args == (CVM.url_cadastro_companhias_abertas(),)
    assert [companhia.codigo_cvm for companhia in companhias] == [9512, 9512, 132, 25658, 27359, 12521]


def test_le_zip_documentos_companhias_abertas() -> None:
    zip_fobj = cria_zip({"ipe_cia_aberta_2026.csv": DOCUMENTOS_AMOSTRA.read_bytes()})
    documentos = list(CVM.le_zip_documentos_companhias_abertas(zip_fobj))

    assert len(documentos) == 10
    assert documentos[0] == DocumentoCompanhiaAberta(
        companhia_cnpj="00000000000191",
        companhia_nome="BANCO DO BRASIL S.A.",
        codigo_cvm=1023,
        data_referencia=datetime.date(2026, 1, 19),
        categoria="Fato Relevante",
        tipo=None,
        especie=None,
        assunto="Fato Relevante Payout 2026 e Datas de Pagamento",
        data_entrega=datetime.date(2026, 1, 19),
        tipo_apresentacao="AP - Apresentação",
        protocolo="001023IPE190120260180917778-84",
        versao=1,
        url_download=(
            "https://www.rad.cvm.gov.br/ENET/frmDownloadDocumento.aspx?Tela=ext&descTipo=IPE&CodigoInstituicao=1"
            "&numProtocolo=1468338&numSequencia=993044&numVersao=1"
        ),
    )

    # Parte dos documentos vem sem protocolo e sem assunto; a data de entrega pode ser diferente da de referência
    sem_protocolo = documentos[1]
    assert (sem_protocolo.categoria, sem_protocolo.protocolo, sem_protocolo.assunto) == (
        "Relatório Proventos",
        None,
        None,
    )
    assert (sem_protocolo.data_referencia, sem_protocolo.data_entrega) == (
        datetime.date(2026, 2, 11),
        datetime.date(2026, 2, 12),
    )

    # O assunto traz aspas e vários itens separados por "||": tudo faz parte do texto
    assembleia = documentos[2]
    assert (assembleia.tipo, assembleia.especie) == ("AGO/E", "Edital de Convocação")
    assert assembleia.assunto is not None
    assert len(assembleia.assunto) == 876
    assert '("CVM")' in assembleia.assunto
    assert assembleia.assunto.count("||") == 9

    # Linha repetida por inteiro no arquivo sai repetida
    assert documentos[3] == documentos[4]
    assert documentos[3].url_download != documentos[0].url_download

    # Companhia estrangeira vem com o CNPJ zerado; a reapresentação tem versão maior que 1
    assert documentos[5].companhia_cnpj == "00000000000000"
    assert (documentos[6].tipo_apresentacao, documentos[6].versao) == ("RE - Reapresentação Espontânea", 2)

    # Espaços nas pontas do assunto saem (aqui, um espaço não separável no fim)
    assert documentos[7].assunto is not None
    assert documentos[7].assunto.endswith("REALIZADA NO DIA 22 DE JANEIRO DE 2025")

    # A data de referência é a informada pela companhia, mesmo quando o ano é absurdo
    assert (documentos[8].data_referencia, documentos[8].data_entrega) == (
        datetime.date(2926, 3, 27),
        datetime.date(2026, 3, 27),
    )

    # Caractere de controle publicado no assunto é mantido
    assert documentos[9].assunto is not None
    assert documentos[9].assunto.startswith("\x07Foram aprovados os honorários")


def test_le_zip_documentos_companhias_abertas_zip_com_mais_de_um_arquivo() -> None:
    conteudo = DOCUMENTOS_AMOSTRA.read_bytes()
    zip_fobj = cria_zip({"ipe_cia_aberta_2025.csv": conteudo, "ipe_cia_aberta_2026.csv": conteudo})
    with pytest.raises(RuntimeError, match="deveria ter um único CSV"):
        list(CVM.le_zip_documentos_companhias_abertas(zip_fobj))


def test_le_zip_documentos_companhias_abertas_sem_data_de_entrega() -> None:
    conteudo = DOCUMENTOS_AMOSTRA.read_bytes().replace(b";2026-01-19;AP - ", b";;AP - ", 1)
    zip_fobj = cria_zip({"ipe_cia_aberta_2026.csv": conteudo})
    with pytest.raises(ValueError, match="Linha 2 do CSV não pode ser convertida: Data obrigatória"):
        list(CVM.le_zip_documentos_companhias_abertas(zip_fobj))


def test_documentos_companhias_abertas_baixa_e_le() -> None:
    cvm = CVM()
    cvm.session = MagicMock()
    cvm.session.get.return_value = MagicMock(
        content=cria_zip({"ipe_cia_aberta_2026.csv": DOCUMENTOS_AMOSTRA.read_bytes()}).getvalue()
    )
    documentos = list(cvm.documentos_companhias_abertas(2026))

    assert cvm.session.get.call_args.args == (CVM.url_documentos_companhias_abertas(2026),)
    assert len(documentos) == 10
