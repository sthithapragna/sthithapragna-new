# Databricks notebook source
# MAGIC %md
# MAGIC # Silver: kestrel.silver.sales_lines
# MAGIC **Asked by:** Meera Shah. One row per real till line, typed and conformed, with no duplicates,
# MAGIC built every morning from what bronze has received.

# COMMAND ----------

# MAGIC %run ./_config

# COMMAND ----------

# MAGIC %md
# MAGIC ## Episode 18's homework: self-checkout by store format

# COMMAND ----------

stores = spark.read.option("header", True).csv(f"{REFERENCE}/stores/stores_2026-09-23.csv")
sunday = spark.table(f"{BRONZE}.pos_transactions").filter("delivered = '2026-10-05' AND is_void = 'N'")
display(sunday.join(stores, "store_id")
        .groupBy("format")
        .agg(F.countDistinct(F.when(F.col("checkout_type") == "SELF", F.col("txn_id"))).alias("self_baskets"),
             F.countDistinct("txn_id").alias("baskets"))
        .withColumn("self_share_pct", F.round(100 * F.col("self_baskets") / F.col("baskets"), 1))
        .orderBy(F.desc("self_share_pct")))

# COMMAND ----------

from pyspark.sql import functions as F, Window

BRONZE_TABLE = f"{BRONZE}.pos_transactions"
SILVER_TABLE = f"{SILVER}.sales_lines"
REPLAY_TABLE = f"{CATALOG}.sandbox.sales_lines_replay"      # practice copy for the replay
SILVER_CHECKPOINT = f"{CHECKPOINTS}/silver_sales_lines"

# COMMAND ----------

# MAGIC %md ## 1. Silver's decisions, in code

# COMMAND ----------

SILVER_COLUMNS = ["txn_id", "store_id", "till_id", "checkout_type", "trading_date", "txn_ts_local",
                  "txn_type", "card_no", "sku", "qty", "unit_price", "discount_amt", "line_total",
                  "payment_type", "is_void", "promo_code", "delivered",
                  "_source_file", "_logical_file", "_ingested_at"]

def conform(bronze_rows):
    return (bronze_rows
            .filter(F.col("txn_id") != "txn_id")                                    # the stray header row
            .select("txn_id", "store_id",
                    F.col("till_id").cast("int").alias("till_id"),
                    "checkout_type",
                    F.to_date("txn_ts", POS_TS_FORMAT).alias("trading_date"),
                    F.to_timestamp_ntz("txn_ts", F.lit(POS_TS_FORMAT)).alias("txn_ts_local"),
                    "txn_type",
                    F.regexp_replace("loyalty_card_no", " ", "").alias("card_no"),     # match the CRM
                    "sku",
                    F.col("qty").cast("int").alias("qty"),
                    F.col("unit_price").cast("decimal(10,2)").alias("unit_price"),
                    F.col("discount_amt").cast("decimal(10,2)").alias("discount_amt"),
                    F.col("line_total").cast("decimal(10,2)").alias("line_total"),
                    "payment_type",
                    (F.col("is_void") == "Y").alias("is_void"),
                    "promo_code",
                    F.to_date("delivered").alias("delivered"),
                    "_source_file",
                    F.regexp_replace(F.element_at(F.split("_source_file", "/"), -1),
                                     "_resend", "").alias("_logical_file"),
                    "_ingested_at"))

def first_delivery_only(rows):
    # One delivery per logical file: a re-sent copy of a file is a duplicate. Identical lines are not.
    first = Window.partitionBy("_logical_file")
    return (rows.withColumn("_first", F.min("delivered").over(first))
                .filter(F.col("delivered") == F.col("_first"))
                .drop("_first"))

# COMMAND ----------

# MAGIC %md ## 2. Replay history: silver goes live on 17 September

# COMMAND ----------

bronze = spark.table(BRONZE_TABLE)
morning_17 = bronze.filter(F.col("delivered") <= "2026-09-17")
later      = bronze.filter(F.col("delivered") >= "2026-09-18")

first_delivery_only(conform(morning_17)).write.mode("overwrite").saveAsTable(REPLAY_TABLE)
first_delivery_only(conform(later)).write.mode("append").saveAsTable(REPLAY_TABLE)

# COMMAND ----------

# MAGIC %sql
# MAGIC SELECT COUNT(*) AS rows_,
# MAGIC        count_if(_logical_file = 'pos_SCO_2026-09-16.csv') AS scotland_16_sep_lines,
# MAGIC        COUNT(DISTINCT CASE WHEN _logical_file = 'pos_SCO_2026-09-16.csv' THEN txn_id END) AS scotland_16_sep_baskets
# MAGIC FROM kestrel.sandbox.sales_lines_replay

# COMMAND ----------

# MAGIC %md ## 3. The fix: check against what silver already holds

# COMMAND ----------

def new_rows_for_silver(bronze_rows, target_table, session):
    rows = first_delivery_only(conform(bronze_rows))
    if session.catalog.tableExists(target_table):
        seen = session.table(target_table).select("_logical_file").distinct()
        rows = rows.join(seen, on="_logical_file", how="left_anti")
    return rows.select(*SILVER_COLUMNS)

new_rows_for_silver(morning_17, REPLAY_TABLE + "_fixed", spark).write.mode("overwrite").saveAsTable(REPLAY_TABLE + "_fixed")
new_rows_for_silver(later, REPLAY_TABLE + "_fixed", spark).write.mode("append").saveAsTable(REPLAY_TABLE + "_fixed")

# COMMAND ----------

# MAGIC %sql
# MAGIC SELECT COUNT(*) AS rows_,
# MAGIC        count_if(_logical_file = 'pos_SCO_2026-09-16.csv') AS scotland_16_sep_lines
# MAGIC FROM kestrel.sandbox.sales_lines_replay_fixed

# COMMAND ----------

# MAGIC %md ## 4. The real silver table, incremental from bronze

# COMMAND ----------

def append_to_silver(batch_df, batch_id):
    session = batch_df.sparkSession                     # the batch's own session: required on serverless
    (new_rows_for_silver(batch_df, SILVER_TABLE, session)
        .write.mode("append").saveAsTable(SILVER_TABLE))

def load_silver_sales_lines():
    query = (spark.readStream.table(BRONZE_TABLE)
             .writeStream
             .foreachBatch(append_to_silver)
             .option("checkpointLocation", SILVER_CHECKPOINT)
             .trigger(availableNow=True)
             .start())
    query.awaitTermination()

load_silver_sales_lines()

# COMMAND ----------

# MAGIC %sql
# MAGIC COMMENT ON TABLE kestrel.silver.sales_lines IS
# MAGIC   'One row per real till line. Typed and conformed from bronze.pos_transactions. One delivery per logical file (re-sent copies skipped); identical lines within a file are real and kept.'

# COMMAND ----------

# MAGIC %md ## 5. Reconcile

# COMMAND ----------

# MAGIC %sql
# MAGIC SELECT COUNT(*) AS rows_,
# MAGIC        SUM(CASE WHEN NOT is_void AND trading_date BETWEEN '2026-09-01' AND '2026-09-30'
# MAGIC                 THEN line_total END)                                             AS september_net_sales,
# MAGIC        count_if(_logical_file = 'pos_SCO_2026-09-16.csv')                          AS scotland_16_sep_lines,
# MAGIC        count_if(card_no LIKE '% %')                                                AS cards_with_spaces,
# MAGIC        MIN(trading_date) AS first_day, MAX(trading_date) AS last_day
# MAGIC FROM kestrel.silver.sales_lines

# COMMAND ----------

# MAGIC %sql
# MAGIC SELECT txn_id, sku, qty, line_total, txn_ts_local
# MAGIC FROM kestrel.silver.sales_lines
# MAGIC WHERE txn_id = '0001-20260901-01-00160'

# COMMAND ----------

load_silver_sales_lines()     # run it again: nothing new in bronze, so nothing changes

# COMMAND ----------

# MAGIC %sql
# MAGIC SELECT COUNT(*) AS rows_ FROM kestrel.silver.sales_lines

# COMMAND ----------

# MAGIC %md
# MAGIC ## Answer for Meera
# MAGIC **`kestrel.silver.sales_lines`**: 2,261,620 real till lines (up to 4 October's trading), typed and conformed.
# MAGIC September net sales from silver: **7,329,830.18**, matching the board pack. Re-sent files are skipped by logical file,
# MAGIC however late they arrive; identical lines within a file are kept. Loads incrementally from bronze, safe to rerun.


# COMMAND ----------

# MAGIC %md
# MAGIC ## Homework
# MAGIC Rerun the **section 2 replay** (the within-batch version, *without* the anti join), but with silver going live on the morning of **18 September** instead of 17:
# MAGIC ```python
# MAGIC bronze = spark.table(BRONZE_TABLE).filter(F.col("delivered") <= "2026-10-05")
# MAGIC morning_18 = bronze.filter(F.col("delivered") <= "2026-09-18")
# MAGIC later_18   = bronze.filter(F.col("delivered") >= "2026-09-19")
# MAGIC ```
# MAGIC Write both batches to `REPLAY_TABLE` exactly as section 2 does, then run section 2's check query.
# MAGIC 1. How many rows?
# MAGIC 2. How many lines for `pos_SCO_2026-09-16.csv`?
# MAGIC 3. Why?
# MAGIC
# MAGIC Put your answer in the comments. The answer opens the next episode.

# COMMAND ----------

# Your answer here
