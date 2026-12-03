-- Auditoria da taxa de match do join ITBI × lotes GeoSampa e diagnóstico dos casos sem match (issue #9e).
-- Consultas somente leitura — servem de relatório quantitativo para documentação.

-- 1) Resumo global da taxa de match (v1: join exato por Setor-Quadra-Lote)
WITH lotes_distintos AS (
    SELECT DISTINCT sql_10
    FROM raw.lotes_geosampa
    WHERE sql_10 IS NOT NULL
      AND lote <> '0000'
)
SELECT
    count(*) AS total_transacoes,
    count(l.sql_10) AS com_match_exato,
    count(*) - count(l.sql_10) AS sem_match_exato,
    round(100.0 * count(l.sql_10) / NULLIF(count(*), 0), 2) AS taxa_match_pct
FROM raw.itbi_transacoes i
LEFT JOIN lotes_distintos l
    ON i.sql_10 = l.sql_10;

-- 2) Diagnóstico das transações com e sem match (classificação por causa)
-- Em São Paulo, lotes em condomínio (edifícios residenciais/comerciais e condomínios horizontais)
-- frequentemente aparecem na camada cartográfica do GeoSampa com `lote = '0000'` (lote matriz/condomínio),
-- enquanto cada unidade autônoma possui seu próprio número de lote no IPTU/ITBI.
WITH lotes_fiscais AS (
    SELECT DISTINCT sql_10
    FROM raw.lotes_geosampa
    WHERE sql_10 IS NOT NULL
      AND lote <> '0000'
),
quadras_geosampa AS (
    SELECT
        setor,
        quadra,
        bool_or(lote = '0000' OR tipo_lote = 'M' OR condominio <> '00') AS tem_lote_condominio
    FROM raw.lotes_geosampa
    WHERE setor IS NOT NULL
      AND quadra IS NOT NULL
    GROUP BY setor, quadra
),
classificado AS (
    SELECT
        CASE
            WHEN i.sql_10 IS NULL THEN '5_sql_nulo_ou_invalido'
            WHEN lf.sql_10 IS NOT NULL THEN '1_match_exato_lote_fiscal'
            WHEN qg.tem_lote_condominio IS TRUE THEN '2_sem_match_quadra_com_condominio_0000'
            WHEN qg.setor IS NOT NULL THEN '3_sem_match_quadra_existente_desdobro_ou_outro_lote'
            ELSE '4_sem_match_setor_quadra_ausente_no_geosampa'
        END AS categoria_match
    FROM raw.itbi_transacoes i
    LEFT JOIN lotes_fiscais lf
        ON i.sql_10 = lf.sql_10
    LEFT JOIN quadras_geosampa qg
        ON i.setor = qg.setor
       AND i.quadra = qg.quadra
)
SELECT
    categoria_match,
    count(*) AS total_transacoes,
    round(100.0 * count(*) / NULLIF(sum(count(*)) OVER (), 0), 2) AS percentual_total
FROM classificado
GROUP BY categoria_match
ORDER BY categoria_match;

-- 3) Taxa de match por tipo de uso do imóvel no IPTU (Top 15 usos por volume)
WITH lotes_fiscais AS (
    SELECT DISTINCT sql_10
    FROM raw.lotes_geosampa
    WHERE sql_10 IS NOT NULL
      AND lote <> '0000'
)
SELECT
    coalesce(i.descricao_uso_iptu, '(sem descrição)') AS descricao_uso_iptu,
    count(*) AS total_transacoes,
    count(lf.sql_10) AS com_match,
    count(*) - count(lf.sql_10) AS sem_match,
    round(100.0 * count(lf.sql_10) / NULLIF(count(*), 0), 2) AS taxa_match_pct
FROM raw.itbi_transacoes i
LEFT JOIN lotes_fiscais lf
    ON i.sql_10 = lf.sql_10
GROUP BY coalesce(i.descricao_uso_iptu, '(sem descrição)')
ORDER BY total_transacoes DESC
LIMIT 15;

-- 4) Validação de integridade espacial e de valores na tabela gerada (features.itbi_geocodificado)
SELECT
    count(*) AS total_geocodificado,
    count(*) FILTER (WHERE NOT ST_IsValid(geom_lote)) AS geom_lote_invalida,
    count(*) FILTER (WHERE NOT ST_IsValid(geom_metric)) AS geom_metric_invalida,
    count(*) FILTER (WHERE NOT ST_IsValid(geometry)) AS geometry_invalida,
    count(*) FILTER (WHERE valor_transacao IS NULL OR valor_transacao <= 0) AS valor_transacao_invalido
FROM features.itbi_geocodificado;

