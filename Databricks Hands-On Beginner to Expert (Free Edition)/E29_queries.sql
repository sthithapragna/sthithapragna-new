-- Episode 29: run these in the SQL Editor.

-- Last episode's homework: stores by region
-- In transformations/stores.sql, below gold_stores_by_format:
CREATE OR REFRESH MATERIALIZED VIEW gold_stores_by_region
COMMENT 'Stores, and stores open 24 hours, in each region, from the current store list.'
AS SELECT region_code, region_name, COUNT(*) AS stores, count_if(is_24h) AS open_24h
FROM silver_stores
GROUP BY region_code, region_name;

-- Then, after a pipeline run, in the SQL Editor:
SELECT * FROM kestrel.declarative.gold_stores_by_region ORDER BY stores DESC;

-- 1. After the first run: reconcile the pipeline against Season 2.
SELECT 'bronze rows' AS check_, (SELECT COUNT(*) FROM kestrel.bronze.pos_transactions) AS season_2,
       (SELECT COUNT(*) FROM kestrel.declarative.bronze_pos_transactions) AS season_3
UNION ALL
SELECT 'silver rows', (SELECT COUNT(*) FROM kestrel.silver.sales_lines),
       (SELECT COUNT(*) FROM kestrel.declarative.silver_sales_lines)
UNION ALL
SELECT 'silver net sales',
       (SELECT SUM(CASE WHEN NOT is_void THEN line_total END) FROM kestrel.silver.sales_lines),
       (SELECT SUM(CASE WHEN NOT is_void THEN line_total END) FROM kestrel.declarative.silver_sales_lines)
UNION ALL
SELECT 'Kensington 1 September',
       (SELECT SUM(net_sales) FROM kestrel.declarative.gold_daily_store_sales WHERE store_id = '0001' AND trading_date = '2026-09-01'),
       (SELECT SUM(CASE WHEN NOT is_void THEN line_total END) FROM kestrel.declarative.silver_sales_lines
         WHERE store_id = '0001' AND trading_date = '2026-09-01');

-- 2. Freshness: the latest trading day in each of the pipeline's till tables.
SELECT 'silver_sales_lines' AS dataset, MAX(trading_date) AS latest_day, COUNT(*) AS rows_
FROM kestrel.declarative.silver_sales_lines
UNION ALL
SELECT 'gold_daily_store_sales', MAX(trading_date), COUNT(*)
FROM kestrel.declarative.gold_daily_store_sales;

-- Homework
-- After the 7 October delivery, gold_daily_store_sales has 14,417 rows. Kestrel has 413 stores and the tills cover 36 trading days (1 September to 6 October): 413 x 36 = 14,868.
-- 
-- Using the pipeline's tables (silver_stores, gold_daily_store_sales), account for the 451 missing store-days exactly. Which stores are they, and why?
-- 
-- Put your answer in the comments. The answer opens episode 30.
