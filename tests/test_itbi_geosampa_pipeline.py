"""Testes unitários da padronização de SQL e parsing do pipeline ITBI-SP × GeoSampa."""

import pandas as pd

from gwr_imoveis.ingest_itbi_sp import _parse_sheet, normalize_sql
from gwr_imoveis.ingest_lotes_geosampa import format_setor_quadra_lote
from gwr_imoveis.join_itbi_geosampa import JOIN_SQL_PATH, AUDIT_SQL_PATH, _split_sql_statements


def test_normalize_sql_recompoe_zeros_a_esquerda_de_inteiro():
    # No Excel da PMSP, '015.042.0123-5' costuma virar o inteiro 1504201235
    sql_11, sql_10, setor, quadra, lote, dv = normalize_sql(1504201235)
    assert sql_11 == "01504201235"
    assert sql_10 == "0150420123"
    assert setor == "015"
    assert quadra == "042"
    assert lote == "0123"
    assert dv == "5"


def test_normalize_sql_com_pontuacao_e_float():
    assert normalize_sql("015.042.0123-5") == (
        "01504201235",
        "0150420123",
        "015",
        "042",
        "0123",
        "5",
    )
    assert normalize_sql("1504201235.0") == (
        "01504201235",
        "0150420123",
        "015",
        "042",
        "0123",
        "5",
    )


def test_normalize_sql_valores_invalidos():
    assert normalize_sql(None) == (None, None, None, None, None, None)
    assert normalize_sql(0) == (None, None, None, None, None, None)
    assert normalize_sql("00000000000") == (None, None, None, None, None, None)
    assert normalize_sql("1234567890123") == (None, None, None, None, None, None)


def test_format_setor_quadra_lote_alinha_com_normalize_sql():
    s, q, l, sql_10 = format_setor_quadra_lote(15, "42", "123")
    assert (s, q, l, sql_10) == ("015", "042", "0123", "0150420123")
    _, itbi_sql_10, _, _, _, _ = normalize_sql(1504201235)
    assert sql_10 == itbi_sql_10


def test_parse_sheet_identifica_aba_mensal_e_ignora_aba_auxiliar():
    df_mensal = pd.DataFrame(
        {
            "N° do Cadastro (SQL)": [1504201235, "083.012.0028-6"],
            "Natureza de Transação": ["1.Compra e venda", "1.Compra e venda"],
            "Valor de Transação (declarado pelo contribuinte)": [850000.0, 1200000.0],
            "Área do Terreno (m2)": [150, 200],
            "Área Construída (m2)": [120, 180],
            "Descrição do uso (IPTU)": ["RESIDENCIAL HORIZONTAL", "APARTAMENTO"],
        }
    )
    parsed = _parse_sheet(df_mensal, sheet_name="JAN-2023", file_name="itbi_2023.xlsx")
    assert parsed is not None
    assert len(parsed) == 2
    assert list(parsed["sql_10"]) == ["0150420123", "0830120028"]
    assert list(parsed["setor"]) == ["015", "083"]

    # Aba auxiliar ("Tabela de usos") não tem coluna SQL nem valor de transação
    df_aux = pd.DataFrame({"Código": [10, 20], "Descrição": ["Residência", "Apartamento"]})
    assert _parse_sheet(df_aux, sheet_name="Tabela de usos", file_name="itbi_2023.xlsx") is None


def test_sql_scripts_possuem_statements_validos():
    join_stmts = _split_sql_statements(JOIN_SQL_PATH.read_text(encoding="utf-8"))
    audit_stmts = _split_sql_statements(AUDIT_SQL_PATH.read_text(encoding="utf-8"))
    assert len(join_stmts) == 6  # DROP, CREATE TABLE, 4 CREATE INDEX
    assert len(audit_stmts) == 4  # 4 queries de auditoria

