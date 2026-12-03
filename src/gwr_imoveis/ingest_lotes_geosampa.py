"""Ingestão da malha de lotes fiscais do GeoSampa para o PostGIS (issue #9b).

Suporta duas formas de obtenção dos dados (--download) além da leitura de arquivos
locais já presentes em `data/external/lotes_geosampa/`:
1. Download dos arquivos Shapefile (.zip) por subprefeitura no portal GeoSampa
   (`DownloadArquivo.aspx`).
2. Download paginado via serviço OGC WFS do GeoSampa (`geoportal:lote_cidadao`),
   útil quando o endpoint de arquivos estáticos muda ou para recortes específicos.

Na carga para `raw.lotes_geosampa`, padroniza as colunas de identificação cadastral:
- `setor` (3 dígitos com zeros à esquerda)
- `quadra` (3 dígitos com zeros à esquerda)
- `lote` (4 dígitos com zeros à esquerda)
- `sql_10` (`setor || quadra || lote`, chave de 10 dígitos para join com o ITBI-SP)
e garante geometria no CRS métrico oficial de São Paulo (`EPSG:31983`, SIRGAS 2000 / UTM 23S).
"""

import argparse
from pathlib import Path
from urllib.parse import quote

import geopandas as gpd
import pandas as pd
import requests
from sqlalchemy import text

from gwr_imoveis.db import get_engine

DEFAULT_OUT_DIR = Path("data/external/lotes_geosampa")
TARGET_CRS = "EPSG:31983"  # SIRGAS 2000 / UTM zone 23S (métrico oficial SP)
USER_AGENT = "gwr-precos-imoveis"

GEOSAMPA_DOWNLOAD_URL = (
    "https://geosampa.prefeitura.sp.gov.br/PaginasPublicas/downloadArquivo.aspx"
)
GEOSAMPA_WFS_URL = "https://wfs.geosampa.prefeitura.sp.gov.br/geoserver/geoportal/ows"
WFS_TYPENAME = "geoportal:lote_cidadao"

# As 32 subprefeituras do município de São Paulo (sufixos usados nos pacotes do GeoSampa)
SUBPREFEITURAS: tuple[str, ...] = (
    "aricanduva",
    "butanta",
    "campo_limpo",
    "capela_do_socorro",
    "casa_verde",
    "cidade_ademar",
    "cidade_tiradentes",
    "ermelino_matarazzo",
    "freguesia_brasilandia",
    "guaianases",
    "ipiranga",
    "itaim_paulista",
    "itaquera",
    "jabaquara",
    "jacana_tremembe",
    "lapa",
    "m_boi_mirim",
    "mooca",
    "parelheiros",
    "penha",
    "perus",
    "pinheiros",
    "pirituba_jaragua",
    "santa_cecilia",
    "santana_tucuruvi",
    "santo_amaro",
    "sao_mateus",
    "sao_miguel_paulista",
    "sapopemba",
    "se",
    "vila_maria_vila_guilherme",
    "vila_mariana",
    "vila_prudente",
)


def _only_digits(val: object) -> str:
    """Extrai apenas dígitos de um valor (tratando floats como 15.0 -> '15')."""
    if val is None or pd.isna(val):
        return ""
    text_val = str(val).strip()
    if text_val.endswith(".0"):
        text_val = text_val[:-2]
    return "".join(ch for ch in text_val if ch.isdigit())


def format_setor_quadra_lote(
    setor: object, quadra: object, lote: object
) -> tuple[str | None, str | None, str | None, str | None]:
    """Padroniza Setor (3), Quadra (3), Lote (4) e chave concatenada `sql_10` (10 dígitos)."""
    s = _only_digits(setor)
    q = _only_digits(quadra)
    l = _only_digits(lote)
    if not s or not q or not l:
        return None, None, None, None
    s_pad = s.zfill(3)[-3:]
    q_pad = q.zfill(3)[-3:]
    l_pad = l.zfill(4)[-4:]
    return s_pad, q_pad, l_pad, f"{s_pad}{q_pad}{l_pad}"


def download_subprefeitura_zip(subprefeitura: str, out_dir: Path) -> Path:
    """Baixa o pacote ZIP de lotes fiscais de uma subprefeitura no portal GeoSampa."""
    out_dir.mkdir(parents=True, exist_ok=True)
    filename = f"SIRGAS_SHP_lotefiscal_{subprefeitura}.zip"
    out_path = out_dir / filename
    if out_path.exists() and out_path.stat().st_size > 0:
        return out_path

    arq_param = quote(f"02_Cadastro\\Lote\\Shapefile\\{filename}", safe="")
    url = f"{GEOSAMPA_DOWNLOAD_URL}?orig=DownloadCamadas&arq={arq_param}&arqTipo=Shapefile"
    with requests.get(
        url,
        headers={"User-Agent": USER_AGENT},
        stream=True,
        timeout=300,
    ) as resp:
        resp.raise_for_status()
        content_type = resp.headers.get("Content-Type", "")
        if "text/html" in content_type.lower():
            raise RuntimeError(
                f"GeoSampa retornou HTML em vez de ZIP para {filename}. "
                "Use --wfs ou coloque os arquivos baixados manualmente em "
                f"{out_dir}."
            )
        with open(out_path, "wb") as f:
            for chunk in resp.iter_content(chunk_size=1024 * 64):
                if chunk:
                    f.write(chunk)
    return out_path


def download_via_wfs(
    out_dir: Path,
    page_size: int = 10000,
    max_pages: int | None = None,
    cql_filter: str | None = None,
) -> list[Path]:
    """Baixa lotes via serviço WFS do GeoSampa em páginas salvas como GeoParquet."""
    out_dir.mkdir(parents=True, exist_ok=True)
    saved_files: list[Path] = []
    page = 0

    while True:
        if max_pages is not None and page >= max_pages:
            break
        start_index = page * page_size
        params = {
            "service": "WFS",
            "version": "1.0.0",
            "request": "GetFeature",
            "typeName": WFS_TYPENAME,
            "outputFormat": "application/json",
            "maxFeatures": str(page_size),
            "startIndex": str(start_index),
            "srsName": TARGET_CRS,
        }
        if cql_filter:
            params["CQL_FILTER"] = cql_filter

        resp = requests.get(
            GEOSAMPA_WFS_URL,
            params=params,
            headers={"User-Agent": USER_AGENT},
            timeout=180,
        )
        resp.raise_for_status()
        data = resp.json()
        features = data.get("features", [])
        if not features:
            break

        gdf = gpd.GeoDataFrame.from_features(features, crs=TARGET_CRS)
        out_path = out_dir / f"lotes_wfs_part_{page:04d}.parquet"
        gdf.to_parquet(out_path)
        saved_files.append(out_path)
        print(f"WFS página {page}: {len(gdf)} lotes salvos em {out_path}")

        if len(features) < page_size:
            break
        page += 1

    return saved_files


def _standardize_lotes_gdf(gdf: gpd.GeoDataFrame, origem: str) -> gpd.GeoDataFrame:
    """Padroniza colunas de Setor/Quadra/Lote e reprojeta geometria para EPSG:31983."""
    gdf = gdf.copy()
    gdf.columns = [c.lower() for c in gdf.columns]

    # Nomes de colunas variam entre o Shapefile (lo_setor, lo_quadra, lo_lote)
    # e a camada WFS lote_cidadao (cd_setor_fiscal, cd_quadra_fiscal, cd_lote)
    col_setor = next(
        (c for c in ("lo_setor", "cd_setor_fiscal", "setor") if c in gdf.columns),
        None,
    )
    col_quadra = next(
        (c for c in ("lo_quadra", "cd_quadra_fiscal", "quadra") if c in gdf.columns),
        None,
    )
    col_lote = next(
        (c for c in ("lo_lote", "cd_lote", "cd_lote_fiscal", "lote") if c in gdf.columns),
        None,
    )
    if not (col_setor and col_quadra and col_lote):
        raise ValueError(
            f"Colunas de Setor/Quadra/Lote não encontradas em {origem}. "
            f"Colunas disponíveis: {list(gdf.columns)}"
        )

    col_condomi = next(
        (c for c in ("lo_condomi", "cd_condominio", "condominio") if c in gdf.columns),
        None,
    )
    col_tp_lote = next(
        (c for c in ("lo_tp_lote", "tp_lote", "tipo_lote") if c in gdf.columns),
        None,
    )
    col_subpref = next(
        (c for c in ("cd_subpref", "subprefeitura") if c in gdf.columns),
        None,
    )

    parsed = [
        format_setor_quadra_lote(s, q, l)
        for s, q, l in zip(gdf[col_setor], gdf[col_quadra], gdf[col_lote])
    ]
    gdf["setor"] = [p[0] for p in parsed]
    gdf["quadra"] = [p[1] for p in parsed]
    gdf["lote"] = [p[2] for p in parsed]
    gdf["sql_10"] = [p[3] for p in parsed]
    gdf["condominio"] = (
        gdf[col_condomi].map(_only_digits).str.zfill(2) if col_condomi else "00"
    )
    gdf["tipo_lote"] = (
        gdf[col_tp_lote].astype(str).str.strip() if col_tp_lote else None
    )
    gdf["cd_subpref"] = (
        gdf[col_subpref].astype(str).str.strip() if col_subpref else None
    )
    gdf["arquivo_origem"] = origem

    if gdf.crs is None:
        gdf = gdf.set_crs(TARGET_CRS)
    elif gdf.crs.to_epsg() != 31983:
        gdf = gdf.to_crs(TARGET_CRS)

    keep_cols = [
        "sql_10",
        "setor",
        "quadra",
        "lote",
        "condominio",
        "tipo_lote",
        "cd_subpref",
        "arquivo_origem",
        "geometry",
    ]
    gdf = gdf[keep_cols].dropna(subset=["sql_10", "geometry"])
    return gdf


def discover_local_files(data_dir: Path) -> list[Path]:
    """Lista arquivos de lotes (.parquet, .gpkg, .zip, .shp) disponíveis em data_dir."""
    if not data_dir.exists():
        return []
    files: list[Path] = []
    for ext in ("*.parquet", "*.gpkg", "*.zip", "*.shp"):
        files.extend(sorted(data_dir.glob(ext)))
    return files


def load_to_postgis(
    files: list[Path],
    table_name: str = "lotes_geosampa",
    schema: str = "raw",
    chunksize: int = 10000,
) -> int:
    """Lê um ou mais arquivos de lotes do GeoSampa e carrega em `raw.lotes_geosampa`."""
    if not files:
        raise FileNotFoundError(
            "Nenhum arquivo de lotes encontrado para carregar. "
            "Use --download, --wfs ou coloque os arquivos em data/external/lotes_geosampa/."
        )

    engine = get_engine()
    total_rows = 0
    first_batch = True

    for path in files:
        if path.suffix.lower() == ".parquet":
            gdf = gpd.read_parquet(path)
        elif path.suffix.lower() == ".zip":
            gdf = gpd.read_file(f"zip://{path.resolve()}")
        else:
            gdf = gpd.read_file(path)

        gdf_clean = _standardize_lotes_gdf(gdf, origem=path.name)
        if gdf_clean.empty:
            continue

        gdf_clean.to_postgis(
            table_name,
            engine,
            schema=schema,
            if_exists="replace" if first_batch else "append",
            index=False,
            chunksize=chunksize,
        )
        first_batch = False
        total_rows += len(gdf_clean)
        print(f"Carregados {len(gdf_clean)} lotes de {path.name} (acumulado: {total_rows})")

    # Cria índices relacionais e espacial para acelerar o join (#9d) e auditoria (#9e)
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
        conn.execute(
            text(
                f"CREATE INDEX IF NOT EXISTS idx_{table_name}_geom "
                f"ON {schema}.{table_name} USING GIST (geometry);"
            )
        )

    return total_rows


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--data-dir",
        type=Path,
        default=DEFAULT_OUT_DIR,
        help=f"Diretório dos arquivos de lotes (padrão: {DEFAULT_OUT_DIR})",
    )
    parser.add_argument(
        "--download",
        action="store_true",
        help="Baixar os ZIPs de lotes por subprefeitura do portal GeoSampa",
    )
    parser.add_argument(
        "--wfs",
        action="store_true",
        help="Baixar lotes via serviço WFS do GeoSampa (alternativa ao download de ZIPs)",
    )
    parser.add_argument(
        "--subprefeitura",
        choices=list(SUBPREFEITURAS) + ["todas"],
        default="todas",
        help="Subprefeitura a baixar quando usar --download (padrão: todas)",
    )
    parser.add_argument(
        "--wfs-max-pages",
        type=int,
        default=None,
        help="Limite opcional de páginas ao usar --wfs (cada página = 10.000 lotes)",
    )
    parser.add_argument(
        "--wfs-cql-filter",
        type=str,
        default=None,
        help="Filtro CQL opcional para o WFS (ex.: cd_setor_fiscal='015')",
    )
    args = parser.parse_args()

    if args.download:
        alvos = (
            list(SUBPREFEITURAS)
            if args.subprefeitura == "todas"
            else [args.subprefeitura]
        )
        for sub in alvos:
            zip_path = download_subprefeitura_zip(sub, args.data_dir)
            print(f"{sub}: salvo em {zip_path}")

    if args.wfs:
        download_via_wfs(
            args.data_dir,
            max_pages=args.wfs_max_pages,
            cql_filter=args.wfs_cql_filter,
        )

    arquivos = discover_local_files(args.data_dir)
    n_lotes = load_to_postgis(arquivos)
    print(f"Concluído: {n_lotes} lotes carregados em raw.lotes_geosampa")

