# Databricks notebook source
# MAGIC %md
# MAGIC # Gold: Kestrel's first star schema
# MAGIC **Asked by:** Meera Shah, for Grace's team. Every join done once, correctly, in gold.
# MAGIC Grain of the fact: **one row per till line**, voids and returns included (flagged). Rebuilt from silver each run.

# COMMAND ----------

# MAGIC %run ./_config

# COMMAND ----------

# MAGIC %md
# MAGIC ## Episode 21's homework: BETWEEN on a price history

# COMMAND ----------

# MAGIC %sql
# MAGIC SELECT COUNT(*)                                                         AS lines_checked,
# MAGIC        count_if(s.unit_price <> p.list_price)                           AS lines_charged_a_different_price,
# MAGIC        MIN(s.trading_date) FILTER (WHERE s.unit_price <> p.list_price)  AS first_day,
# MAGIC        MAX(s.trading_date) FILTER (WHERE s.unit_price <> p.list_price)  AS last_day
# MAGIC FROM kestrel.silver.sales_lines s
# MAGIC JOIN kestrel.silver.products p
# MAGIC   ON  s.sku = p.sku
# MAGIC   AND s.trading_date BETWEEN p.valid_from AND COALESCE(p.valid_to, DATE'9999-12-31')
# MAGIC WHERE NOT s.is_void

# COMMAND ----------

# MAGIC %md ## 1. dim_date: one row per day of 2026

# COMMAND ----------

# MAGIC %sql
# MAGIC CREATE OR REPLACE TABLE kestrel.gold.dim_date
# MAGIC COMMENT 'One row per calendar day of 2026. date_key = yyyymmdd.'
# MAGIC AS
# MAGIC SELECT CAST(date_format(d, 'yyyyMMdd') AS INT)   AS date_key,
# MAGIC        d                                          AS date,
# MAGIC        date_format(d, 'EEEE')                     AS day_name,
# MAGIC        dayofweek(d) IN (1, 7)                     AS is_weekend,
# MAGIC        weekofyear(d)                              AS iso_week,
# MAGIC        date_format(d, 'MMMM')                     AS month_name,
# MAGIC        CAST(date_format(d, 'yyyyMM') AS INT)      AS month_key,
# MAGIC        quarter(d)                                 AS quarter
# MAGIC FROM (SELECT explode(sequence(DATE'2026-01-01', DATE'2026-12-31', INTERVAL 1 DAY)) AS d)

# COMMAND ----------

# MAGIC %md ## 2. dim_store and dim_product, each with an unknown member

# COMMAND ----------

# MAGIC %sql
# MAGIC CREATE OR REPLACE TABLE kestrel.gold.dim_store
# MAGIC COMMENT 'One row per store. store_key = xxhash64(store_id); -1 = unknown store.'
# MAGIC AS
# MAGIC SELECT xxhash64(store_id) AS store_key, store_id, store_name, format,
# MAGIC        region_code, region_name, town, is_24h, open_date
# MAGIC FROM kestrel.silver.stores
# MAGIC UNION ALL
# MAGIC SELECT -1, 'UNKNOWN', 'Unknown store', 'Unknown', 'UNK', 'Unknown', 'Unknown', false, NULL

# COMMAND ----------

# MAGIC %sql
# MAGIC CREATE OR REPLACE TABLE kestrel.gold.dim_product
# MAGIC COMMENT 'One row per product price version (SCD Type 2). product_key = xxhash64(sku, valid_from); -1 = unknown item.'
# MAGIC AS
# MAGIC SELECT xxhash64(sku, valid_from) AS product_key, sku, product_name, category, brand,
# MAGIC        list_price, unit_cost, valid_from, valid_to, is_current
# MAGIC FROM kestrel.silver.products
# MAGIC UNION ALL
# MAGIC SELECT -1, 'UNKNOWN', 'Unknown item', 'Unknown', 'Unknown',
# MAGIC        NULL, NULL, DATE'1900-01-01', NULL, true

# COMMAND ----------

# MAGIC %sql
# MAGIC SELECT 'dim_date' AS dim, COUNT(*) AS rows_, COUNT(DISTINCT date_key) AS keys FROM kestrel.gold.dim_date
# MAGIC UNION ALL SELECT 'dim_store', COUNT(*), COUNT(DISTINCT store_key) FROM kestrel.gold.dim_store
# MAGIC UNION ALL SELECT 'dim_product', COUNT(*), COUNT(DISTINCT product_key) FROM kestrel.gold.dim_product

# COMMAND ----------

# MAGIC %md ## 3. The fact, first attempt

# COMMAND ----------

# MAGIC %sql
# MAGIC CREATE OR REPLACE TABLE kestrel.gold.fact_sales_line AS
# MAGIC SELECT CAST(date_format(s.trading_date, 'yyyyMMdd') AS INT) AS date_key,
# MAGIC        st.store_key, p.product_key,
# MAGIC        s.txn_id, s.till_id, s.checkout_type, s.txn_type, s.payment_type, s.card_no, s.promo_code,
# MAGIC        s.qty, s.unit_price, s.discount_amt, s.line_total, s.is_void,
# MAGIC        s.trading_date, s.store_id, s.sku, s._source_file
# MAGIC FROM kestrel.silver.sales_lines s
# MAGIC JOIN kestrel.gold.dim_store st ON st.store_id = s.store_id
# MAGIC JOIN kestrel.gold.dim_product p
# MAGIC   ON  p.sku = s.sku
# MAGIC   AND s.trading_date >= p.valid_from
# MAGIC   AND (p.valid_to IS NULL OR s.trading_date < p.valid_to)

# COMMAND ----------

# MAGIC %sql
# MAGIC -- Reconcile gold to silver: rows and net sales
# MAGIC SELECT 'silver' AS layer, COUNT(*) AS rows_, SUM(CASE WHEN NOT is_void THEN line_total END) AS net_sales
# MAGIC FROM kestrel.silver.sales_lines
# MAGIC UNION ALL
# MAGIC SELECT 'gold', COUNT(*), SUM(CASE WHEN NOT is_void THEN line_total END)
# MAGIC FROM kestrel.gold.fact_sales_line

# COMMAND ----------

# MAGIC %sql
# MAGIC -- Which silver lines didn't make it?
# MAGIC SELECT s.sku, COUNT(*) AS lines
# MAGIC FROM kestrel.silver.sales_lines s
# MAGIC LEFT ANTI JOIN kestrel.gold.fact_sales_line f
# MAGIC   ON f.txn_id = s.txn_id AND f._source_file = s._source_file AND f.sku = s.sku
# MAGIC GROUP BY s.sku

# COMMAND ----------

# MAGIC %md ## 4. Keep every fact: left joins, and -1

# COMMAND ----------

# MAGIC %sql
# MAGIC CREATE OR REPLACE TABLE kestrel.gold.fact_sales_line
# MAGIC COMMENT 'One row per till line (voids and returns included, flagged). Rebuilt from silver.sales_lines each run. Unmatched keys = -1.'
# MAGIC AS
# MAGIC SELECT CAST(date_format(s.trading_date, 'yyyyMMdd') AS INT) AS date_key,
# MAGIC        COALESCE(st.store_key, -1)  AS store_key,
# MAGIC        COALESCE(p.product_key, -1) AS product_key,
# MAGIC        s.txn_id, s.till_id, s.checkout_type, s.txn_type, s.payment_type, s.card_no, s.promo_code,
# MAGIC        s.qty, s.unit_price, s.discount_amt, s.line_total, s.is_void,
# MAGIC        s.trading_date, s.store_id, s.sku, s._source_file
# MAGIC FROM kestrel.silver.sales_lines s
# MAGIC LEFT JOIN kestrel.gold.dim_store st ON st.store_id = s.store_id
# MAGIC LEFT JOIN kestrel.gold.dim_product p
# MAGIC   ON  p.sku = s.sku
# MAGIC   AND s.trading_date >= p.valid_from
# MAGIC   AND (p.valid_to IS NULL OR s.trading_date < p.valid_to)

# COMMAND ----------

# MAGIC %sql
# MAGIC SELECT 'silver' AS layer, COUNT(*) AS rows_, SUM(CASE WHEN NOT is_void THEN line_total END) AS net_sales
# MAGIC FROM kestrel.silver.sales_lines
# MAGIC UNION ALL
# MAGIC SELECT 'gold', COUNT(*), SUM(CASE WHEN NOT is_void THEN line_total END)
# MAGIC FROM kestrel.gold.fact_sales_line

# COMMAND ----------

# MAGIC %sql
# MAGIC SELECT count_if(product_key = -1) AS unknown_product_lines,
# MAGIC        count_if(store_key = -1)   AS unknown_store_lines
# MAGIC FROM kestrel.gold.fact_sales_line

# COMMAND ----------

# MAGIC %md ## 5. A store that arrived late (planted problem 18)

# COMMAND ----------

# MAGIC %sql
# MAGIC -- If dim_store had been built from the 31 August list, these lines would have been keyed -1
# MAGIC SELECT store_id, COUNT(*) AS lines, MIN(trading_date) AS first_day
# MAGIC FROM kestrel.silver.sales_lines
# MAGIC WHERE store_id NOT IN (SELECT store_id FROM kestrel.bronze.ref_stores WHERE snapshot_date = '2026-08-31')
# MAGIC GROUP BY store_id

# COMMAND ----------

# MAGIC %sql
# MAGIC -- Rebuilt from silver today, every Solihull line has its real key
# MAGIC SELECT st.store_name, COUNT(*) AS lines
# MAGIC FROM kestrel.gold.fact_sales_line f JOIN kestrel.gold.dim_store st USING (store_key)
# MAGIC WHERE f.store_id = '0413'
# MAGIC GROUP BY st.store_name

# COMMAND ----------

# MAGIC %md ## 6. What gold is for: questions without joins to get wrong

# COMMAND ----------

# MAGIC %sql
# MAGIC SELECT st.format, SUM(f.line_total) AS september_net_sales
# MAGIC FROM kestrel.gold.fact_sales_line f
# MAGIC JOIN kestrel.gold.dim_store st USING (store_key)
# MAGIC JOIN kestrel.gold.dim_date  d  USING (date_key)
# MAGIC WHERE NOT f.is_void AND d.month_key = 202609
# MAGIC GROUP BY st.format
# MAGIC ORDER BY september_net_sales DESC

# COMMAND ----------

# MAGIC %sql
# MAGIC SELECT p.category, SUM(f.line_total) AS september_net_sales
# MAGIC FROM kestrel.gold.fact_sales_line f
# MAGIC JOIN kestrel.gold.dim_product p USING (product_key)
# MAGIC JOIN kestrel.gold.dim_date    d USING (date_key)
# MAGIC WHERE NOT f.is_void AND d.month_key = 202609
# MAGIC GROUP BY p.category
# MAGIC ORDER BY september_net_sales DESC

# COMMAND ----------

# MAGIC %md
# MAGIC ## Answer for Meera and Grace
# MAGIC Gold star: `fact_sales_line` (one row per till line) with `dim_date`, `dim_store` and `dim_product` (price versions).
# MAGIC Gold reconciles to silver exactly: **2,261,620** rows, **8,379,188.99** net sales. September by format matches the board pack.
# MAGIC 1,156 lines on SKU 000000 point at "Unknown item" instead of disappearing.


# COMMAND ----------

# MAGIC %md
# MAGIC ## Homework
# MAGIC Using only the gold star (`fact_sales_line`, `dim_store`, `dim_date`): **what was the average basket at Kestrel's Local stores in September?**
# MAGIC
# MAGIC - Average basket = net sales divided by the number of baskets. Leave out voided lines, as every query in this notebook does.
# MAGIC - A basket is one `txn_id`.
# MAGIC - Hint: what is the grain of `fact_sales_line`?
# MAGIC
# MAGIC Put your answer in the comments. The answer is at the start of episode 23.

# COMMAND ----------

# Your answer here
