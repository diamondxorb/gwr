-- Join relacional/espacial entre transações do ITBI-SP e a malha de lotes do GeoSampa (issue #9d).
-- Gera a tabela `features.itbi_geocodificado` associando cada transação que teve match
-- pelo código SQL de 10 dígitos (`setor || quadra || lote`) à geometria oficial do lote.
--
-- Convenção de colunas de geometria (alinhada com raw.king_county_house_sales):
--   * `geom_lote`   : geometry(MultiPolygon, 31983) — polígono exato do lote fiscal em SIRGAS 2000 / UTM 23S
--   * `geom_metric` : geometry(Point, 31983)        — ponto na superfície do lote em metros (para ST_Distance, ST_DWithin e GWR)
--   * `geometry`    : geometry(Point, 4326)         — ponto em WGS 84 (lat/lon) para visualização e mapas interativos

DROP TABLE IF EXISTS features.itbi_geocodificado;

CREATE TABLE features.itbi_geocodificado AS
WITH lotes_unicos AS (
    -- Garante relação 1:1 por sql_10 caso um lote apareça fragmentado em mais de um polígono
    SELECT
        sql_10,
        setor,
        quadra,
        lote,
        max(condominio) AS condominio_geosampa,
        max(tipo_lote) AS tipo_lote_geosampa,
        max(cd_subpref) AS cd_subpref,
        ST_Multi(
            ST_CollectionExtract(
                ST_MakeValid(ST_Union(geometry)),
                3
            )
        )::geometry(MultiPolygon, 31983) AS geom_lote
    FROM raw.lotes_geosampa
    WHERE sql_10 IS NOT NULL
      AND lote <> '0000'
    GROUP BY sql_10, setor, quadra, lote
)
SELECT
    i.sql_11,
    i.sql_10,
    i.setor,
    i.quadra,
    i.lote,
    i.digito_verificador,
    i.sql_original,
    i.situacao_sql,
    i.logradouro,
    i.numero,
    i.complemento,
    i.bairro,
    i.cep,
    i.natureza_transacao,
    i.valor_transacao,
    i.data_transacao,
    i.valor_venal_referencia,
    i.proporcao_transmitida,
    i.valor_venal_proporcional,
    i.base_calculo,
    i.tipo_financiamento,
    i.valor_financiado,
    i.area_terreno_m2,
    i.testada_m,
    i.fracao_ideal,
    i.area_construida_m2,
    i.uso_iptu,
    i.descricao_uso_iptu,
    i.padrao_iptu,
    i.descricao_padrao_iptu,
    i.acc_iptu,
    i.aba_origem,
    i.arquivo_origem,
    l.condominio_geosampa,
    l.tipo_lote_geosampa,
    l.cd_subpref,
    round(ST_Area(l.geom_lote)::numeric, 2) AS area_poligono_lote_m2,
    l.geom_lote,
    ST_PointOnSurface(l.geom_lote)::geometry(Point, 31983) AS geom_metric,
    ST_Transform(ST_PointOnSurface(l.geom_lote), 4326)::geometry(Point, 4326) AS geometry,
    ST_Y(ST_Transform(ST_PointOnSurface(l.geom_lote), 4326)) AS lat,
    ST_X(ST_Transform(ST_PointOnSurface(l.geom_lote), 4326)) AS long
FROM raw.itbi_transacoes i
INNER JOIN lotes_unicos l
    ON i.sql_10 = l.sql_10;

CREATE INDEX IF NOT EXISTS idx_itbi_geocodificado_sql_10
    ON features.itbi_geocodificado (sql_10);

CREATE INDEX IF NOT EXISTS idx_itbi_geocodificado_geom_metric
    ON features.itbi_geocodificado USING GIST (geom_metric);

CREATE INDEX IF NOT EXISTS idx_itbi_geocodificado_geom_lote
    ON features.itbi_geocodificado USING GIST (geom_lote);

CREATE INDEX IF NOT EXISTS idx_itbi_geocodificado_geometry
    ON features.itbi_geocodificado USING GIST (geometry);

