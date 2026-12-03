"""Executa o join ITBI-SP × lotes GeoSampa (#9d) e imprime o relatório de match (#9e)."""

import argparse
from pathlib import Path

import pandas as pd
from sqlalchemy import text

from gwr_imoveis.db import get_engine

SQL_DIR = Path("sql")
JOIN_SQL_PATH = SQL_DIR / "03_itbi_geosampa_join.sql"
AUDIT_SQL_PATH = SQL_DIR / "04_itbi_match_audit.sql"


def _split_sql_statements(sql_text: str) -> list[str]:
    """Separa um script SQL em instruções individuais ignorando blocos vazios/comentários."""
    statements: list[str] = []
    for raw_stmt in sql_text.split(";"):
        lines = [
            line
            for line in raw_stmt.splitlines()
            if line.strip() and not line.strip().startswith("--")
        ]
        if lines:
            statements.append("\n".join(lines))
    return statements


def run_join(join_sql_path: Path = JOIN_SQL_PATH) -> int:
    """Executa `sql/03_itbi_geosampa_join.sql` e retorna o total de linhas em `features.itbi_geocodificado`."""
    engine = get_engine()
    sql_text = join_sql_path.read_text(encoding="utf-8")
    with engine.begin() as conn:
        for stmt in _split_sql_statements(sql_text):
            conn.execute(text(stmt))
        total = conn.execute(
            text("SELECT count(*) FROM features.itbi_geocodificado;")
        ).scalar()
    return int(total or 0)


def run_audit(audit_sql_path: Path = AUDIT_SQL_PATH) -> list[pd.DataFrame]:
    """Executa cada consulta de `sql/04_itbi_match_audit.sql` e retorna os DataFrames de resultado."""
    engine = get_engine()
    sql_text = audit_sql_path.read_text(encoding="utf-8")
    statements = _split_sql_statements(sql_text)
    results: list[pd.DataFrame] = []
    with engine.connect() as conn:
        for stmt in statements:
            df = pd.read_sql_query(text(stmt), conn)
            results.append(df)
    return results


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--apenas-auditoria",
        action="store_true",
        help="Pular a recriação de features.itbi_geocodificado e rodar apenas a auditoria (#9e)",
    )
    args = parser.parse_args()

    if not args.apenas_auditoria:
        total_joined = run_join()
        print(
            f"Tabela features.itbi_geocodificado criada com {total_joined} transações geocodificadas.\n"
        )

    titulos = [
        "1) Resumo Global da Taxa de Match (v1: Setor-Quadra-Lote)",
        "2) Diagnóstico das Transações Com e Sem Match por Causa",
        "3) Taxa de Match por Tipo de Uso do Imóvel no IPTU (Top 15)",
        "4) Validação de Integridade Espacial e Valores (features.itbi_geocodificado)",
    ]
    tabelas = run_audit()
    for titulo, df_res in zip(titulos, tabelas):
        print(f"=== {titulo} ===")
        print(df_res.to_string(index=False))
        print()

