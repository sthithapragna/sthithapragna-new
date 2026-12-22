-- Episode 28: run these in the SQL Editor.

-- 1. Before creating the pipeline: its schema.
CREATE SCHEMA IF NOT EXISTS kestrel.declarative
COMMENT 'Season 3: the lakehouse rebuilt as one Lakeflow Spark Declarative Pipeline (Kestrel declarative).';

-- 2. After each pipeline run: what's in the schema.
SELECT 'bronze_ref_stores' AS dataset, COUNT(*) AS rows_ FROM kestrel.declarative.bronze_ref_stores
UNION ALL
SELECT 'silver_stores', COUNT(*) FROM kestrel.declarative.silver_stores;

SELECT * FROM kestrel.declarative.gold_stores_by_format ORDER BY stores DESC;

-- 3. Bronze keeps every snapshot, and says which is which.
SELECT snapshot_date, COUNT(*) AS rows_ FROM kestrel.declarative.bronze_ref_stores GROUP BY snapshot_date ORDER BY snapshot_date;

-- Homework
-- Add a materialized view called gold_stores_by_region to transformations/stores.sql. For each region, count the stores, and how many of them are open 24 hours (is_24h), from Kestrel's current store list. Run the pipeline, then query it here.
-- 
-- Which region has the most stores, and which region has the most 24-hour stores?
-- 
-- Put your answer in the comments. The answer opens episode 29.
