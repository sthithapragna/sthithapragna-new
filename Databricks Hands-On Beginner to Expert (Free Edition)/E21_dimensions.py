# Databricks notebook source
# MAGIC %md
# MAGIC # Stores and products in silver, and Tom's till price check
# MAGIC **Asked by:** Tom Ashworth. Which till lines were charged a price different from the list price?

# COMMAND ----------

# MAGIC %run ./_config

# COMMAND ----------

# MAGIC %md
# MAGIC ## Episode 20's homework: September's busiest day for web orders

# COMMAND ----------

# MAGIC %sql
# MAGIC SELECT d AS day,
# MAGIC        count_if(order_date = d)              AS orders_by_uk_date,
# MAGIC        count_if(to_date(created_ts_utc) = d) AS orders_by_utc_date
# MAGIC FROM kestrel.silver.web_orders
# MAGIC CROSS JOIN (SELECT explode(sequence(DATE'2026-09-01', DATE'2026-09-30', INTERVAL 1 DAY)) AS d)
# MAGIC GROUP BY d
# MAGIC ORDER BY orders_by_uk_date DESC
# MAGIC LIMIT 5

# COMMAND ----------

from pyspark.sql import functions as F

SILVER_STORES = f"{SILVER}.stores"
SILVER_PRODUCTS = f"{SILVER}.products"
PRODUCTS_TYPE1 = f"{CATALOG}.sandbox.products_current"      # the simple way, for comparison

# COMMAND ----------

# MAGIC %md ## 1. Bronze for the reference snapshots (Auto Loader, as in episode 17)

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

load_bronze_reference("stores")
load_bronze_reference("products")

# COMMAND ----------

# MAGIC %sql
# MAGIC SELECT 'stores' AS ref, snapshot_date, COUNT(*) AS rows_ FROM kestrel.bronze.ref_stores GROUP BY snapshot_date
# MAGIC UNION ALL
# MAGIC SELECT 'products', snapshot_date, COUNT(*) FROM kestrel.bronze.ref_products GROUP BY snapshot_date
# MAGIC ORDER BY ref, snapshot_date

# COMMAND ----------

# MAGIC %md ## 2. Stores: SCD Type 1 (what is true now)

# COMMAND ----------

latest_stores = (spark.table(f"{BRONZE}.ref_stores")
    .filter(F.col("snapshot_date") == spark.table(f"{BRONZE}.ref_stores").agg(F.max("snapshot_date")).first()[0])
    .select("store_id", "store_name", "format", "region_code", "region_name", "town", "postcode",
            F.to_date("open_date").alias("open_date"),
            F.col("sqft").cast("int").alias("sqft"),
            (F.col("is_24h") == "Y").alias("is_24h")))
latest_stores.createOrReplaceTempView("e21_latest_stores")

spark.sql(f"CREATE TABLE IF NOT EXISTS {SILVER_STORES} AS SELECT * FROM e21_latest_stores WHERE 1 = 0")
display(spark.sql(f"""
    MERGE INTO {SILVER_STORES} AS t
    USING e21_latest_stores AS s
    ON t.store_id = s.store_id
    WHEN MATCHED THEN UPDATE SET *
    WHEN NOT MATCHED THEN INSERT *"""))

# COMMAND ----------

# MAGIC %md ## 3. Products the simple way (Type 1), and Tom's price check

# COMMAND ----------

(spark.table(f"{BRONZE}.ref_products")
    .filter(F.col("snapshot_date") == "2026-09-14")
    .select("sku", "product_name", F.col("list_price").cast("decimal(10,2)").alias("list_price"))
    .write.mode("overwrite").saveAsTable(PRODUCTS_TYPE1))

# COMMAND ----------

# MAGIC %sql
# MAGIC SELECT COUNT(*)                                                   AS lines_charged_a_different_price,
# MAGIC        COUNT(DISTINCT s.sku)                                      AS products,
# MAGIC        COUNT(DISTINCT s.store_id)                                 AS stores,
# MAGIC        MIN(s.trading_date) AS first_day, MAX(s.trading_date) AS last_day,
# MAGIC        count_if(s.unit_price > p.list_price)                      AS looks_overcharged,
# MAGIC        count_if(s.unit_price < p.list_price)                      AS looks_undercharged
# MAGIC FROM kestrel.silver.sales_lines s
# MAGIC JOIN kestrel.sandbox.products_current p ON s.sku = p.sku
# MAGIC WHERE NOT s.is_void AND s.unit_price <> p.list_price

# COMMAND ----------

# MAGIC %sql
# MAGIC SELECT snapshot_date, sku, product_name, list_price
# MAGIC FROM kestrel.bronze.ref_products
# MAGIC WHERE sku = '100276'
# MAGIC ORDER BY snapshot_date

# COMMAND ----------

# MAGIC %md ## 4. Products as SCD Type 2 (what was true on a given day)

# COMMAND ----------

# MAGIC %sql
# MAGIC CREATE TABLE IF NOT EXISTS kestrel.silver.products (
# MAGIC   sku STRING NOT NULL, product_name STRING, category STRING, brand STRING,
# MAGIC   list_price DECIMAL(10,2), unit_cost DECIMAL(10,2),
# MAGIC   valid_from DATE NOT NULL, valid_to DATE, is_current BOOLEAN NOT NULL)
# MAGIC COMMENT 'Products, SCD Type 2 on list_price. Join facts on trading_date >= valid_from AND (valid_to IS NULL OR trading_date < valid_to).'

# COMMAND ----------

def apply_product_snapshot(snapshot_date):
    view = "e21_snap_" + snapshot_date.replace("-", "_")                   # unique name (episode 06)
    (spark.table(f"{BRONZE}.ref_products")
        .filter(F.col("snapshot_date") == snapshot_date)
        .select("sku", "product_name", "category", "brand",
                F.col("list_price").cast("decimal(10,2)").alias("list_price"),
                F.col("unit_cost").cast("decimal(10,2)").alias("unit_cost"),
                "snapshot_date")
        .createOrReplaceTempView(view))
    return spark.sql(f"""
        MERGE INTO {SILVER_PRODUCTS} AS t
        USING (
            SELECT sku AS merge_key, * FROM {view}
            UNION ALL
            SELECT NULL AS merge_key, s.*
            FROM {view} s JOIN {SILVER_PRODUCTS} p
              ON s.sku = p.sku AND p.is_current AND s.list_price <> p.list_price
        ) AS s
        ON t.sku = s.merge_key AND t.is_current
        WHEN MATCHED AND s.list_price <> t.list_price THEN
            UPDATE SET is_current = false, valid_to = s.snapshot_date
        WHEN NOT MATCHED THEN
            INSERT (sku, product_name, category, brand, list_price, unit_cost, valid_from, valid_to, is_current)
            VALUES (s.sku, s.product_name, s.category, s.brand, s.list_price, s.unit_cost,
                    s.snapshot_date, NULL, true)""")

def apply_new_product_snapshots():
    applied = spark.table(SILVER_PRODUCTS).agg(F.max("valid_from")).first()[0]
    snapshots = [str(r[0]) for r in spark.table(f"{BRONZE}.ref_products")
                 .select("snapshot_date").distinct().orderBy("snapshot_date").collect()]
    for snap in snapshots:
        if applied is not None and snap <= str(applied):
            print(f"{snap}: skipped, not newer than {applied}")
            continue
        display(apply_product_snapshot(snap))

apply_new_product_snapshots()

# COMMAND ----------

# MAGIC %sql
# MAGIC SELECT COUNT(*) AS rows_, count_if(is_current) AS current_versions, count_if(NOT is_current) AS closed_versions
# MAGIC FROM kestrel.silver.products

# COMMAND ----------

# MAGIC %sql
# MAGIC SELECT sku, product_name, list_price, valid_from, valid_to, is_current
# MAGIC FROM kestrel.silver.products WHERE sku = '100276' ORDER BY valid_from

# COMMAND ----------

apply_new_product_snapshots()          # run it again: both snapshots are skipped

# COMMAND ----------

# MAGIC %md ## 5. Tom's price check, against the price valid on the day

# COMMAND ----------

# MAGIC %sql
# MAGIC SELECT COUNT(*)                                   AS lines_checked,
# MAGIC        count_if(s.unit_price <> p.list_price)     AS lines_charged_a_different_price
# MAGIC FROM kestrel.silver.sales_lines s
# MAGIC JOIN kestrel.silver.products p
# MAGIC   ON  s.sku = p.sku
# MAGIC   AND s.trading_date >= p.valid_from
# MAGIC   AND (p.valid_to IS NULL OR s.trading_date < p.valid_to)
# MAGIC WHERE NOT s.is_void

# COMMAND ----------

# MAGIC %sql
# MAGIC -- Orphans: lines no product will ever match (episode 22)
# MAGIC SELECT sku, COUNT(*) AS lines FROM kestrel.silver.sales_lines
# MAGIC WHERE NOT is_void AND sku NOT IN (SELECT sku FROM kestrel.silver.products)
# MAGIC GROUP BY sku

# COMMAND ----------

# MAGIC %md
# MAGIC ## Answer for Tom
# MAGIC Against the price valid on each trading day, **no till line was charged a different price** (2,226,509 checked).
# MAGIC The 121,263 "errors" came from comparing September sales with prices that only started on 14 September.
# MAGIC `silver.products` now keeps price history (SCD Type 2): 4,300 rows, 4,000 current.


# COMMAND ----------

# MAGIC %md
# MAGIC ## Homework
# MAGIC A colleague rewrites Tom's as-of price check (section 5) with `BETWEEN`, because it reads more naturally:
# MAGIC ```sql
# MAGIC ON  s.sku = p.sku
# MAGIC AND s.trading_date BETWEEN p.valid_from AND COALESCE(p.valid_to, DATE'9999-12-31')
# MAGIC ```
# MAGIC Run their version against `kestrel.silver.sales_lines` and `kestrel.silver.products` (non-void lines, as in section 5).
# MAGIC 1. How many lines does it say were charged a different price?
# MAGIC 2. On which trading day or days?
# MAGIC 3. Were the tills really wrong?
# MAGIC
# MAGIC Put your answer in the comments. The answer opens the next episode.

# COMMAND ----------

# Your answer here
