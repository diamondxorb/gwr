"""Ingestão das planilhas de transações imobiliárias (ITBI-SP) para o PostGIS (issue #9c).

Lê os arquivos anuais/mensais (.xlsx ou .ods) disponibilizados pela Secretaria Municipal
da Fazenda de São Paulo, percorre todas as abas mensais de transações, padroniza o código
cadastral SQL (Setor-Quadra-Lote-DV, recompondo zeros à esquerda suprimidos pelo Excel) e
carrega a tabela `raw.itbi_transacoes` pronta para o join com `raw.lotes_geosampa`.
"""

import argparse
import re
import unicodedata
from pathlib import Path
from urllib.parse import urljoin

import pandas as pd
import requests
from sqlalchemy import text

from gwr_imoveis.db import get_engine

DEFAULT_RAW_DIR = Path("data/raw/itbi")
ITBI_PORTAL_URL = (
    "https://www.prefeitura.sp.gov.br/cidade/secretarias/fazenda/"
    "acesso_a_informacao/index.php?p=31501"
)
USER_AGENT = "gwr-precos-imoveis"


def _strip_accents(val: str) -> str:
    """Remove acentos e normaliza string para comparação de nomes de colunas."""
    nfkd = unicodedata.normalize("NFKD", str(val))
    return "".join(c for c in nfkd if not unicodedata.combining(c)).lower().strip()


def normalize_sql(
    raw_val: object,
) -> tuple[str | None, str | None, str | None, str | None, str | None, str | None]:
    """Padroniza o N° do Cadastro (SQL) do ITBI-SP (11 dígitos: SSS.QQQ.LLLL-D).

    No Excel da Prefeitura, o SQL costuma vir salvo como inteiro sem zeros à esquerda
    (ex.: `1504201235` em vez de `01504201235`) ou formatado com pontuação
    (`015.042.0123-5`).

    Retorna:
        (sql_11, sql_10, setor, quadra, lote, digito_verificador)
        ou (None, None, None, None, None, None) se o valor for nulo/inválido.
    """
    if raw_val is None or pd.isna(raw_val):
        return None, None, None, None, None, None

    text_val = str(raw_val).strip()
    if text_val.endswith(".0"):
        text_val = text_val[:-2]

    digits = "".join(ch for ch in text_val if ch.isdigit())
    if not digits or len(digits) > 11:
        return None, None, None, None, None, None

    sql_11 = digits.zfill(11)
    if sql_11 == "00000000000":
        return None, None, None, None, None, None

    setor = sql_11[0:3]
    quadra = sql_11[3:6]
    lote = sql_11[6:10]
    dv = sql_11[10:11]
    sql_10 = f"{setor}{quadra}{lote}"
    return sql_11, sql_10, setor, quadra, lote, dv


def download_itbi_year(ano: int, raw_dir: Path = DEFAULT_RAW_DIR) -> Path:
    """Busca o link da planilha anual do ITBI no portal da Fazenda SP e baixa o arquivo."""
    raw_dir.mkdir(parents=True, exist_ok=True)
    resp = requests.get(
        ITBI_PORTAL_URL,
        headers={"User-Agent": USER_AGENT},
        timeout=60,
    )
    resp.raise_for_status()

    # Procura links .xlsx ou .ods que contenham o ano solicitado no href ou no texto
    pattern = re.compile(
        rf'href=["\']([^"\']*?(?:{ano})[^"\']*?\.(?:xlsx|ods))["\']',
        flags=re.IGNORECASE,
    )
    matches = pattern.findall(resp.text)
    if not matches:
        raise RuntimeError(
            f"Não foi encontrado link de planilha ITBI para o ano {ano} em {ITBI_PORTAL_URL}. "
            f"Baixe manualmente e salve em {raw_dir}."
        )

    file_url = urljoin(ITBI_PORTAL_URL, matches[0])
    ext = ".ods" if file_url.lower().endswith(".ods") else ".xlsx"
    out_path = raw_dir / f"itbi_sp_{ano}{ext}"

    with requests.get(
        file_url,
        headers={"User-Agent": USER_AGENT},
        stream=True,
        timeout=300,
    ) as dl_resp:
        dl_resp.raise_for_status()
        with open(out_path, "wb") as f:
            for chunk in dl_resp.iter_content(chunk_size=1024 * 64):
                if chunk:
                    f.write(chunk)

    return out_path


# Mapeamento flexível de palavras-chave do cabeçalho original para nomes snake_case
COLUMN_PATTERNS: list[tuple[str, str]] = [
    (r"cadastro|sql$", "sql_original"),
    (r"^situacao.*sql", "situacao_sql"),
    (r"logradouro", "logradouro"),
    (r"^numero", "numero"),
    (r"complemento", "complemento"),
    (r"bairro", "bairro"),
    (r"^referencia", "referencia"),
    (r"^cep", "cep"),
    (r"natureza.*transac", "natureza_transacao"),
    (r"valor.*transac", "valor_transacao"),
    (r"data.*transac", "data_transacao"),
    (r"valor.*venal.*referencia$", "valor_venal_referencia"),
    (r"proporcao.*transmitida", "proporcao_transmitida"),
    (r"valor.*venal.*proporcional", "valor_venal_proporcional"),
    (r"base.*calculo", "base_calculo"),
    (r"tipo.*financiamento", "tipo_financiamento"),
    (r"valor.*financiado", "valor_financiado"),
    (r"cartorio", "cartorio_registro"),
    (r"matricula", "matricula_imovel"),
    (r"area.*terreno", "area_terreno_m2"),
    (r"testada", "testada_m"),
    (r"fracao.*ideal", "fracao_ideal"),
    (r"area.*construida", "area_construida_m2"),
    (r"^uso.*iptu", "uso_iptu"),
    (r"descricao.*uso", "descricao_uso_iptu"),
    (r"^padrao.*iptu", "padrao_iptu"),
    (r"descricao.*padrao", "descricao_padrao_iptu"),
    (r"^acc", "acc_iptu"),
]


def _map_columns(columns: list[object]) -> dict[object, str]:
    """Mapeia os nomes de colunas de uma aba do ITBI para nomes padronizados."""
    mapping: dict[object, str] = {}
    used_targets: set[str] = set()
    for col in columns:
        norm = _strip_accents(str(col))
        for pattern, target in COLUMN_PATTERNS:
            if target not in used_targets and re.search(pattern, norm):
                mapping[col] = target
                used_targets.add(target)
                break
    return mapping


def _parse_sheet(df_raw: pd.DataFrame, sheet_name: str, file_name: str) -> pd.DataFrame | None:
    """Identifica o cabeçalho da aba, padroniza colunas e normaliza o SQL.

    Retorna None caso a aba seja apenas auxiliar (ex.: 'Tabela de usos', 'Observações').
    """
    if df_raw.empty:
        return None

    col_map = _map_columns(list(df_raw.columns))
    # Se o cabeçalho não estava na primeira linha, procura nas primeiras 10 linhas
    if "sql_original" not in col_map.values():
        header_idx = None
        for idx in range(min(10, len(df_raw))):
            row_vals = [str(v) for v in df_raw.iloc[idx].values]
            candidate_map = _map_columns(row_vals)
            if "sql_original" in candidate_map.values() and "valor_transacao" in candidate_map.values():
                header_idx = idx
                break
        if header_idx is None:
            return None
        new_cols = list(df_raw.iloc[header_idx].values)
        df_raw = df_raw.iloc[header_idx + 1 :].reset_index(drop=True)
        df_raw.columns = new_cols
        col_map = _map_columns(list(df_raw.columns))

    if "sql_original" not in col_map.values():
        return None

    df = df_raw[list(col_map.keys())].rename(columns=col_map).copy()
    # Remove linhas totalmente vazias ao final da planilha
    df = df.dropna(how="all")
    if df.empty:
        return None

    parsed_sql = [normalize_sql(v) for v in df["sql_original"]]
    df["sql_original"] = df["sql_original"].astype(str).str.strip()
    df["sql_11"] = [p[0] for p in parsed_sql]
    df["sql_10"] = [p[1] for p in parsed_sql]
    df["setor"] = [p[2] for p in parsed_sql]
    df["quadra"] = [p[3] for p in parsed_sql]
    df["lote"] = [p[4] for p in parsed_sql]
    df["digito_verificador"] = [p[5] for p in parsed_sql]

    numeric_cols = [
        "valor_transacao",
        "valor_venal_referencia",
        "proporcao_transmitida",
        "valor_venal_proporcional",
        "base_calculo",
        "valor_financiado",
        "area_terreno_m2",
        "testada_m",
        "fracao_ideal",
        "area_construida_m2",
        "acc_iptu",
    ]
    for col in numeric_cols:
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors="coerce")

    if "data_transacao" in df.columns:
        df["data_transacao"] = pd.to_datetime(
            df["data_transacao"], errors="coerce", dayfirst=True
        )

    df["aba_origem"] = sheet_name
    df["arquivo_origem"] = file_name
    return df


def read_itbi_workbook(path: Path) -> pd.DataFrame:
    """Lê todas as abas mensais de transações de um arquivo .xlsx ou .ods do ITBI-SP."""
    sheets_dict = pd.read_excel(path, sheet_name=None)
    frames: list[pd.DataFrame] = []
    for sheet_name, df_sheet in sheets_dict.items():
        parsed = _parse_sheet(df_sheet, sheet_name=sheet_name, file_name=path.name)
        if parsed is not None and not parsed.empty:
            frames.append(parsed)
            print(f"  Aba '{sheet_name}' ({path.name}): {len(parsed)} transações lidas")

    if not frames:
        raise ValueError(f"Nenhuma aba de transações ITBI identificada em {path}")
    return pd.concat(frames, ignore_index=True)


def discover_itbi_files(raw_dir: Path) -> list[Path]:
    """Encontra todos os arquivos .xlsx e .ods no diretório informado."""
    if not raw_dir.exists():
        return []
    files: list[Path] = []
    for ext in ("*.xlsx", "*.ods"):
        files.extend(sorted(raw_dir.glob(ext)))
    return files


def load_to_postgis(
    files: list[Path],
    table_name: str = "itbi_transacoes",
    schema: str = "raw",
    chunksize: int = 10000,
) -> int:
    """Carrega os arquivos de transações ITBI no PostGIS em `raw.itbi_transacoes`."""
    if not files:
        raise FileNotFoundError(
            "Nenhum arquivo .xlsx/.ods encontrado. "
            "Use --download ou coloque as planilhas em data/raw/itbi/."
        )

    engine = get_engine()
    total_rows = 0
    first_batch = True

    for path in files:
        df = read_itbi_workbook(path)
        df.to_sql(
            table_name,
            engine,
            schema=schema,
            if_exists="replace" if first_batch else "append",
            index=False,
            chunksize=chunksize,
        )
        first_batch = False
        total_rows += len(df)
        print(f"Carregadas {len(df)} linhas de {path.name} (acumulado: {total_rows})")

    with engine.begin() as conn:
        conn.execute(
            text(
                f"CREATE INDEX IF NOT EXISTS idx_{table_name}_sql_10 "
                f"ON {schema}.{table_name} (sql_10);"
            )
        )
        conn.execute(
            text(
                f"CREATE INDEX IF NOT EXISTS idx_{table_name}_setor_quadra "
                f"ON {schema}.{table_name} (setor, quadra);"
            )
        )

    return total_rows


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--raw-dir",
        type=Path,
        default=DEFAULT_RAW_DIR,
        help=f"Diretório com as planilhas do ITBI (padrão: {DEFAULT_RAW_DIR})",
    )
    parser.add_argument(
        "--arquivo",
        type=Path,
        default=None,
        help="Caminho de uma planilha específica (.xlsx/.ods) a carregar",
    )
    parser.add_argument(
        "--download",
        action="store_true",
        help="Baixar a planilha anual do portal da Secretaria da Fazenda antes de carregar",
    )
    parser.add_argument(
        "--ano",
        type=int,
        default=2023,
        help="Ano de referência para --download (padrão: 2023)",
    )
    args = parser.parse_args()

    if args.download:
        downloaded = download_itbi_year(args.ano, args.raw_dir)
        print(f"Planilha ITBI {args.ano} salva em {downloaded}")

    arquivos = [args.arquivo] if args.arquivo else discover_itbi_files(args.raw_dir)
    n_rows = load_to_postgis(arquivos)
    print(f"Concluído: {n_rows} transações carregadas em raw.itbi_transacoes")

