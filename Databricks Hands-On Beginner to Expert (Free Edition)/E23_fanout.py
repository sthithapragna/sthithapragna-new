# Databricks notebook source
# MAGIC %md
# MAGIC # How much of September came from promotions?
# MAGIC **Asked by:** Grace Liu, for the commercial team. Price cuts or multibuys: which worked better?
# MAGIC Control: September net sales = **7,329,830.18** (the board pack, episode 08).

# COMMAND ----------

# MAGIC %run ./_config

# COMMAND ----------

# MAGIC %md
# MAGIC ## Episode 22's homework: the average basket

# COMMAND ----------

# MAGIC %sql
# MAGIC SELECT st.format,
# MAGIC        COUNT(DISTINCT f.txn_id)                                AS baskets,
# MAGIC        SUM(f.line_total)                                       AS net_sales,
# MAGIC        ROUND(SUM(f.line_total) / COUNT(DISTINCT f.txn_id), 2)  AS avg_basket,
# MAGIC        ROUND(AVG(f.line_total), 2)                             AS avg_line_not_basket
# MAGIC FROM kestrel.gold.fact_sales_line f
# MAGIC JOIN kestrel.gold.dim_store st USING (store_key)
# MAGIC JOIN kestrel.gold.dim_date  d  USING (date_key)
# MAGIC WHERE NOT f.is_void AND d.month_key = 202609
# MAGIC GROUP BY st.format
# MAGIC ORDER BY avg_basket DESC

# COMMAND ----------

from pyspark.sql import functions as F

# COMMAND ----------

# MAGIC %md ## 1. Promotions into bronze and silver

# COMMAND ----------

def load_bronze_reference(name):
    checkpoint = f"{CHECKPOINTS}/bronze_ref_{name}"
    (spark.readStream
        .format("cloudFiles")
        .option("cloudFiles.format", "csv")
        .option("header", True)
        .option("cloudFiles.schemaLocation", f"{checkpoint}/_schema")
        .load(f"{REFERENCE}/{name}")
        .select("*",
                F.to_date(F.regexp_extract(F.col("_metadata.file_name"), r"(\d{4}-\d{2}-\d{2})", 1)).alias("snapshot_date"),
                F.col("_metadata.file_path").alias("_source_file"),
                F.current_timestamp().alias("_ingested_at"))
        .writeStream
        .option("checkpointLocation", checkpoint)
        .option("mergeSchema", "true")
        .trigger(availableNow=True)
        .toTable(f"{BRONZE}.ref_{name}")
        .awaitTermination())

load_bronze_reference("promotions")

# COMMAND ----------

# MAGIC %sql
# MAGIC CREATE OR REPLACE TABLE kestrel.silver.promotions
# MAGIC COMMENT 'One row per promotion. Promotions can overlap for the same SKU: join through one-row-per-SKU-per-day, never directly.'
# MAGIC AS
# MAGIC SELECT promo_id, sku, promo_type,
# MAGIC        CAST(discount_pct AS DECIMAL(4,2)) AS discount_pct,
# MAGIC        CAST(start_date AS DATE) AS start_date,
# MAGIC        CAST(end_date AS DATE)   AS end_date
# MAGIC FROM kestrel.bronze.ref_promotions
# MAGIC WHERE snapshot_date = (SELECT MAX(snapshot_date) FROM kestrel.bronze.ref_promotions)

# COMMAND ----------

# MAGIC %sql
# MAGIC SELECT COUNT(*) AS promotions, COUNT(DISTINCT sku) AS products,
# MAGIC        (SELECT COUNT(*) FROM (SELECT sku FROM kestrel.silver.promotions GROUP BY sku HAVING COUNT(*) > 1)) AS products_with_two
# MAGIC FROM kestrel.silver.promotions

# COMMAND ----------

# MAGIC %md ## 2. Grace's first attempt

# COMMAND ----------

# MAGIC %sql
# MAGIC WITH joined AS (
# MAGIC   SELECT f.line_total, p.promo_id
# MAGIC   FROM kestrel.gold.fact_sales_line f
# MAGIC   LEFT JOIN kestrel.silver.promotions p
# MAGIC     ON  p.sku = f.sku
# MAGIC     AND f.trading_date BETWEEN p.start_date AND p.end_date
# MAGIC   WHERE NOT f.is_void AND f.trading_date BETWEEN '2026-09-01' AND '2026-09-30')
# MAGIC SELECT CASE WHEN promo_id IS NULL THEN 'Not on promotion' ELSE 'On promotion' END AS bucket,
# MAGIC        COUNT(*) AS lines, SUM(line_total) AS net_sales
# MAGIC FROM joined GROUP BY 1
# MAGIC UNION ALL
# MAGIC SELECT 'September total', COUNT(*), SUM(line_total) FROM joined

# COMMAND ----------

# MAGIC %sql
# MAGIC -- The same September lines, before any join
# MAGIC SELECT COUNT(*) AS lines, SUM(line_total) AS net_sales
# MAGIC FROM kestrel.gold.fact_sales_line
# MAGIC WHERE NOT is_void AND trading_date BETWEEN '2026-09-01' AND '2026-09-30'

# COMMAND ----------

# MAGIC %md ## 3. Why the total went up

# COMMAND ----------

# MAGIC %sql
# MAGIC SELECT COUNT(*) AS product_days_with_two_live_promotions, COUNT(DISTINCT sku) AS products
# MAGIC FROM (
# MAGIC   SELECT p.sku, d.day
# MAGIC   FROM kestrel.silver.promotions p
# MAGIC   LATERAL VIEW explode(sequence(p.start_date, p.end_date, INTERVAL 1 DAY)) d AS day
# MAGIC   GROUP BY p.sku, d.day
# MAGIC   HAVING COUNT(*) > 1)

# COMMAND ----------

# MAGIC %sql
# MAGIC SELECT p.promo_id, p.sku, pr.product_name, p.promo_type, p.discount_pct, p.start_date, p.end_date
# MAGIC FROM kestrel.silver.promotions p
# MAGIC JOIN kestrel.gold.dim_product pr ON pr.sku = p.sku AND pr.is_current
# MAGIC WHERE p.sku = '101107'
# MAGIC ORDER BY p.start_date

# COMMAND ----------

# MAGIC %md ## 4. Join at the same grain: one promotion per product per day

# COMMAND ----------

# MAGIC %sql
# MAGIC CREATE OR REPLACE TEMPORARY VIEW e23_promo_day AS
# MAGIC SELECT sku, promo_date, promo_id, promo_type, discount_pct
# MAGIC FROM (
# MAGIC   SELECT p.sku, d.promo_date, p.promo_id, p.promo_type, p.discount_pct,
# MAGIC          row_number() OVER (PARTITION BY p.sku, d.promo_date
# MAGIC                             ORDER BY p.discount_pct DESC, p.promo_id) AS rn     -- the till applies the best discount
# MAGIC   FROM kestrel.silver.promotions p
# MAGIC   LATERAL VIEW explode(sequence(p.start_date, p.end_date, INTERVAL 1 DAY)) d AS promo_date)
# MAGIC WHERE rn = 1

# COMMAND ----------

# MAGIC %sql
# MAGIC WITH joined AS (
# MAGIC   SELECT f.line_total, f.discount_amt, d.promo_id, d.promo_type
# MAGIC   FROM kestrel.gold.fact_sales_line f
# MAGIC   LEFT JOIN e23_promo_day d
# MAGIC     ON d.sku = f.sku AND d.promo_date = f.trading_date
# MAGIC   WHERE NOT f.is_void AND f.trading_date BETWEEN '2026-09-01' AND '2026-09-30')
# MAGIC SELECT COALESCE(promo_type, 'Not on promotion') AS bucket,
# MAGIC        COUNT(*) AS lines, SUM(line_total) AS net_sales, SUM(discount_amt) AS discount_given
# MAGIC FROM joined GROUP BY 1
# MAGIC UNION ALL
# MAGIC SELECT 'September total', COUNT(*), SUM(line_total), SUM(discount_amt) FROM joined

# COMMAND ----------

# MAGIC %md ## 5. Proof: the tills record the applied promotion from 22 September

# COMMAND ----------

# MAGIC %sql
# MAGIC SELECT COUNT(*)                                                           AS lines_since_22_sep,
# MAGIC        count_if(f.promo_code IS NOT NULL)                                 AS lines_with_a_till_promo_code,
# MAGIC        count_if(COALESCE(d.promo_id, '') = COALESCE(f.promo_code, ''))    AS derived_matches_till
# MAGIC FROM kestrel.gold.fact_sales_line f
# MAGIC LEFT JOIN e23_promo_day d ON d.sku = f.sku AND d.promo_date = f.trading_date
# MAGIC WHERE NOT f.is_void AND f.trading_date BETWEEN '2026-09-22' AND '2026-09-30'

# COMMAND ----------

# MAGIC %md ## 6. Add the applied promotion to the fact, and reconcile

# COMMAND ----------

# MAGIC %sql
# MAGIC CREATE OR REPLACE TABLE kestrel.gold.fact_sales_line
# MAGIC COMMENT 'One row per till line (voids and returns included, flagged). Rebuilt from silver each run. Unmatched keys = -1. applied_promo_id: the best live promotion that day.'
# MAGIC AS
# MAGIC WITH promo_day AS (
# MAGIC   SELECT sku, promo_date, promo_id, promo_type FROM (
# MAGIC     SELECT p.sku, d.promo_date, p.promo_id, p.promo_type,
# MAGIC            row_number() OVER (PARTITION BY p.sku, d.promo_date ORDER BY p.discount_pct DESC, p.promo_id) AS rn
# MAGIC     FROM kestrel.silver.promotions p
# MAGIC     LATERAL VIEW explode(sequence(p.start_date, p.end_date, INTERVAL 1 DAY)) d AS promo_date)
# MAGIC   WHERE rn = 1)
# MAGIC SELECT CAST(date_format(s.trading_date, 'yyyyMMdd') AS INT) AS date_key,
# MAGIC        COALESCE(st.store_key, -1)  AS store_key,
# MAGIC        COALESCE(p.product_key, -1) AS product_key,
# MAGIC        s.txn_id, s.till_id, s.checkout_type, s.txn_type, s.payment_type, s.card_no, s.promo_code,
# MAGIC        pd.promo_id AS applied_promo_id, pd.promo_type,
# MAGIC        s.qty, s.unit_price, s.discount_amt, s.line_total, s.is_void,
# MAGIC        s.trading_date, s.store_id, s.sku, s._source_file
# MAGIC FROM kestrel.silver.sales_lines s
# MAGIC LEFT JOIN kestrel.gold.dim_store st ON st.store_id = s.store_id
# MAGIC LEFT JOIN kestrel.gold.dim_product p
# MAGIC   ON  p.sku = s.sku AND s.trading_date >= p.valid_from AND (p.valid_to IS NULL OR s.trading_date < p.valid_to)
# MAGIC LEFT JOIN promo_day pd ON pd.sku = s.sku AND pd.promo_date = s.trading_date

# COMMAND ----------

# MAGIC %sql
# MAGIC SELECT 'silver' AS layer, COUNT(*) AS rows_, SUM(CASE WHEN NOT is_void THEN line_total END) AS net_sales
# MAGIC FROM kestrel.silver.sales_lines
# MAGIC UNION ALL
# MAGIC SELECT 'gold', COUNT(*), SUM(CASE WHEN NOT is_void THEN line_total END)
# MAGIC FROM kestrel.gold.fact_sales_line

# COMMAND ----------

# MAGIC %md
# MAGIC ## Answer for Grace
# MAGIC September promotions drove **203,328.44** of net sales (83,725 lines), not 227,057.32: overlapping promotions had counted
# MAGIC 6,401 lines twice. Price cuts 102,018.56 and multibuys 101,309.88: almost identical, each costing about 29,700 in discount.
# MAGIC The applied promotion matches the tills' own promo codes on every line since 22 September. It is now on `gold.fact_sales_line`.


# COMMAND ----------

# MAGIC %md
# MAGIC ## Homework
# MAGIC A colleague wants **September's net sales by category**, and writes this. It runs, and every category gets a believable number.
# MAGIC
# MAGIC ```sql
# MAGIC SELECT p.category, SUM(f.line_total) AS net_sales
# MAGIC FROM kestrel.gold.fact_sales_line f
# MAGIC LEFT JOIN kestrel.gold.dim_product p ON p.sku = f.sku
# MAGIC WHERE NOT f.is_void AND f.trading_date BETWEEN '2026-09-01' AND '2026-09-30'
# MAGIC GROUP BY p.category
# MAGIC ```
# MAGIC
# MAGIC **By how much does it overstate September's total net sales (the board pack: 7,329,830.18), and which category is overstated the most?**
# MAGIC
# MAGIC Hint: before any join, ask how many rows the other side has per key.
# MAGIC
# MAGIC Put your answer in the comments. The answer is at the start of episode 24.

# COMMAND ----------

# Your answer here
