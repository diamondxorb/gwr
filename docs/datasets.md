# Fontes de Dados e Decisões de Geocodificação

Este documento detalha a origem, o processo de download, a padronização cadastral e a estratégia de geocodificação adotada para os dois datasets do projeto.

---

## 1. King County House Sales (Kaggle)

- **Origem:** [House Sales in King County, USA (`harlfoxem/housesalesprediction`)](https://www.kaggle.com/datasets/harlfoxem/housesalesprediction)
- **Cobertura:** 21.613 transações entre maio/2014 e maio/2015 na região metropolitana de Seattle (King County, WA).
- **Geometria:** Lat/lon nativo (`EPSG:4326`), reprojetado para `EPSG:32610` (WGS 84 / UTM zone 10N) na coluna `geom_metric` via [`sql/01_king_county_metric_crs.sql`](../sql/01_king_county_metric_crs.sql).
- **Como ingerir:**
  ```bash
  python -m gwr_imoveis.ingest_king_county --download
  psql -h localhost -U gwr_user -d gwr_imoveis -f sql/01_king_county_metric_crs.sql
  psql -h localhost -U gwr_user -d gwr_imoveis -f sql/02_king_county_data_quality.sql
  ```

---

## 2. ITBI São Paulo × Malha de Lotes do GeoSampa

### 2.1 Fontes oficiais

1. **Guias de ITBI Pagas (Secretaria Municipal da Fazenda — PMSP):**
   - Portal: [Dados das Transações Imobiliárias com recolhimento de ITBI](https://www.prefeitura.sp.gov.br/cidade/secretarias/fazenda/acesso_a_informacao/index.php?p=31501)
   - Formato: Planilhas anuais (`.xlsx` / `.ods`) divididas em 12 abas mensais (`JAN`, `FEV`, ..., `DEZ`), onde cada linha representa uma Declaração de Transações Imobiliárias (DTI) quitada.
   - Chave cadastral: Coluna **`N° do Cadastro (SQL)`** (11 dígitos no formato `SSS.QQQ.LLLL-D`: 3 dígitos de Setor, 3 de Quadra, 4 de Lote e 1 Dígito Verificador).

2. **Malha de Lotes Fiscais (GeoSampa — SMUL/PMSP):**
   - Portal: [GeoSampa — Cadastro Fiscal > Lotes](https://geosampa.prefeitura.sp.gov.br/)
   - Formato: Pacotes Shapefile (`.zip`) divididos pelas 32 subprefeituras (`SIRGAS_SHP_lotefiscal_<subprefeitura>.zip`) ou serviço OGC WFS (`geoportal:lote_cidadao`).
   - CRS nativo: `EPSG:31983` (**SIRGAS 2000 / UTM zone 23S**, métrico em metros).
   - Chave cadastral: Colunas separadas `lo_setor` (3 dígitos), `lo_quadra` (3 dígitos), `lo_lote` (4 dígitos), além de `lo_condomi` e `lo_tp_lote`.

---

### 2.2 Padronização do código SQL (`sql_10`)

Nas planilhas `.xlsx` do ITBI, o campo `N° do Cadastro (SQL)` frequentemente é armazenado como número inteiro pelo Excel, o que **suprime zeros à esquerda** do Setor (ex.: `015.042.0123-5` vira `1504201235` ou `1504201235.0`). Já na camada de lotes do GeoSampa, o dígito verificador do IPTU não faz parte da chave cartográfica do lote.

Para garantir o casamento exato entre as bases:
1. Em [`src/gwr_imoveis/ingest_itbi_sp.py`](../src/gwr_imoveis/ingest_itbi_sp.py) (`normalize_sql`), removemos caracteres não numéricos e sufixos `.0`, recompomos 11 dígitos com zeros à esquerda (`sql_11 = digits.zfill(11)`) e extraímos os 10 primeiros dígitos (`sql_10 = setor (3) + quadra (3) + lote (4)`).
2. Em [`src/gwr_imoveis/ingest_lotes_geosampa.py`](../src/gwr_imoveis/ingest_lotes_geosampa.py) (`format_setor_quadra_lote`), preenchemos `setor` (3), `quadra` (3) e `lote` (4) com zeros à esquerda e geramos a mesma chave `sql_10`.

---

### 2.3 Estratégia de Geocodificação (v1) e Comportamento em Condomínios

- **Estratégia principal (#9a / #9d):** Join relacional/espacial pelo código `sql_10` (`Setor + Quadra + Lote`) em [`sql/03_itbi_geosampa_join.sql`](../sql/03_itbi_geosampa_join.sql), gerando `features.itbi_geocodificado` com:
  - `geom_lote` (`MultiPolygon`, `EPSG:31983`): polígono oficial do lote;
  - `geom_metric` (`Point`, `EPSG:31983`): ponto representativo na superfície do lote (`ST_PointOnSurface`) em metros, utilizado para cálculo de distâncias no PostGIS e ajuste do GWR;
  - `geometry` (`Point`, `EPSG:4326`): coordenadas reprojetadas em WGS 84 para mapas.
- **Por que transações de apartamentos ficam sem match direto no v1 (#9e):**
  - Na cartografia fiscal de São Paulo (GeoSampa), lotes de **condomínios** (edifícios residenciais/comerciais e condomínios horizontais, identificados por `lo_tp_lote = 'M'` ou `lo_condomi <> '00'`) são representados na malha de lotes com **`lo_lote = '0000'`**, enquanto cada apartamento/unidade autônoma possui seu próprio número de lote individual no cadastro do IPTU/ITBI (ex.: `0001`, `0002`, ...).
  - Na **v1**, apenas transações com match inequívoco de lote fiscal (`lote <> '0000'`) entram em `features.itbi_geocodificado` (predominantemente imóveis horizontais, terrenos e prédios sob matrícula única).
  - O script [`sql/04_itbi_match_audit.sql`](../sql/04_itbi_match_audit.sql) mede exatamente a taxa de match global, separa os não-matches causados por quadras com condomínio (`lote = '0000'`) dos causados por desdobros/remembramentos e detalha a taxa de match por categoria de uso do IPTU.

---

### 2.4 Como rodar o pipeline ITBI-SP + GeoSampa

```bash
# 1. Baixar e carregar a malha de lotes do GeoSampa (todas as 32 subprefeituras) em raw.lotes_geosampa
python -m gwr_imoveis.ingest_lotes_geosampa --download

# Alternativa via WFS do GeoSampa (caso prefira paginar direto do GeoServer):
# python -m gwr_imoveis.ingest_lotes_geosampa --wfs

# 2. Baixar e carregar um ano fechado do ITBI-SP (ex.: 2023) em raw.itbi_transacoes
python -m gwr_imoveis.ingest_itbi_sp --download --ano 2023

# 3. Executar o join (#9d) gerando features.itbi_geocodificado e imprimir o relatório de auditoria (#9e)
python -m gwr_imoveis.join_itbi_geosampa
```

