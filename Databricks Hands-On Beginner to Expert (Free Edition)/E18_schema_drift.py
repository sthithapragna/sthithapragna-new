# Databricks notebook source
# MAGIC %md
# MAGIC # Monday 5 October: the till vendor upgraded every store
# MAGIC Self-checkouts are now reported separately. Nobody told the data team.
# MAGIC **Before this notebook:** import simulator 1.1 over your `kestrel_simulator`, and run it with mode `next_day`.

# COMMAND ----------

# MAGIC %run ./_config

# COMMAND ----------

# MAGIC %md
# MAGIC ## Episode 17's homework: the latest till timestamp in bronze

# COMMAND ----------

# MAGIC %sql
# MAGIC SELECT MAX(txn_ts)                                          AS max_as_text,
# MAGIC        MAX(CASE WHEN txn_id <> 'txn_id' THEN txn_ts END)    AS max_as_text_without_header_row,
# MAGIC        MAX(try_to_timestamp(txn_ts, 'dd/MM/yyyy HH:mm:ss')) AS latest_till_time
# MAGIC FROM kestrel.bronze.pos_transactions
# MAGIC WHERE delivered <= '2026-10-04'

# COMMAND ----------

from pyspark.sql import functions as F

TABLE = f"{BRONZE}.pos_transactions"
CHECKPOINT = f"{CHECKPOINTS}/bronze_pos_transactions"
NEW = f"{POS}/delivered=2026-10-05"
OLD = f"{POS}/delivered=2026-10-04"

# COMMAND ----------

# MAGIC %md ## 1. Look before you load

# COMMAND ----------

print(dbutils.fs.head(f"{OLD}/pos_LON_2026-10-03.csv", 200))
print("-" * 60)
print(dbutils.fs.head(f"{NEW}/pos_LON_2026-10-04.csv", 200))

# COMMAND ----------

# MAGIC %md ## 2. The declared schema from episode 07, on the new file

# COMMAND ----------

display(spark.read.option("header", True).schema(POS_SCHEMA)
             .csv(f"{NEW}/pos_LON_2026-10-04.csv")
             .select("txn_id", "till_id", "txn_ts", "txn_type", "loyalty_card_no",
                     "qty", "line_total", "is_void")
             .limit(5))

# COMMAND ----------

# MAGIC %md ## 3. Bronze, with episode 17's load unchanged

# COMMAND ----------

def load_bronze_pos(checkpoint, allow_new_columns=False):
    writer = (spark.readStream
              .format("cloudFiles")
              .option("cloudFiles.format", "csv")
              .option("header", True)
              .option("cloudFiles.schemaLocation", f"{checkpoint}/_schema")
              .load(POS)
              .select("*",
                      F.col("_metadata.file_path").alias("_source_file"),
                      F.current_timestamp().alias("_ingested_at"))
              .writeStream
              .option("checkpointLocation", checkpoint)
              .trigger(availableNow=True))
    if allow_new_columns:
        writer = writer.option("mergeSchema", "true")           # let the Delta table evolve
    query = writer.toTable(TABLE)
    query.awaitTermination()
    return query

# COMMAND ----------

load_bronze_pos(CHECKPOINT)          # run 1: expect it to stop

# COMMAND ----------

load_bronze_pos(CHECKPOINT)          # run 2: expect it to stop again, differently

# COMMAND ----------

load_bronze_pos(CHECKPOINT, allow_new_columns=True)      # run 3

# COMMAND ----------

# MAGIC %md ## 4. Check bronze

# COMMAND ----------

# MAGIC %sql
# MAGIC DESCRIBE TABLE kestrel.bronze.pos_transactions

# COMMAND ----------

# MAGIC %sql
# MAGIC SELECT delivered >= '2026-10-05' AS after_upgrade, checkout_type, COUNT(*) AS rows_
# MAGIC FROM kestrel.bronze.pos_transactions
# MAGIC GROUP BY 1, 2
# MAGIC ORDER BY 1, 2

# COMMAND ----------

# MAGIC %sql
# MAGIC SELECT COUNT(*) AS rows_, COUNT(DISTINCT _source_file) AS files,
# MAGIC        (SELECT COUNT(*) FROM (SELECT _source_file FROM kestrel.bronze.pos_transactions
# MAGIC                               GROUP BY _source_file HAVING COUNT(DISTINCT _ingested_at) > 1)) AS files_loaded_more_than_once
# MAGIC FROM kestrel.bronze.pos_transactions

# COMMAND ----------

# MAGIC %sql
# MAGIC SELECT txn_id, till_id, checkout_type, txn_ts, sku, qty, line_total
# MAGIC FROM kestrel.bronze.pos_transactions
# MAGIC WHERE delivered = '2026-10-05'
# MAGIC LIMIT 5

# COMMAND ----------

# MAGIC %md ## 5. The alternative: a fixed schema, with nothing lost

# COMMAND ----------

FIXED_14_COLUMNS = ", ".join(f"{c} STRING" for c in
    ["txn_id", "store_id", "till_id", "txn_ts", "txn_type", "loyalty_card_no", "sku", "qty",
     "unit_price", "discount_amt", "line_total", "payment_type", "is_void", "promo_code"])

(spark.readStream
    .format("cloudFiles")
    .option("cloudFiles.format", "csv")
    .option("header", True)
    .schema(FIXED_14_COLUMNS)
    .option("rescuedDataColumn", "_rescued_data")
    .load(NEW)
    .writeStream
    .option("checkpointLocation", f"{CHECKPOINTS}/sandbox_pos_rescued_demo")
    .trigger(availableNow=True)
    .toTable(f"{CATALOG}.sandbox.pos_rescued_demo")
    .awaitTermination())

# COMMAND ----------

# MAGIC %sql
# MAGIC SELECT txn_id, till_id, txn_ts, _rescued_data
# MAGIC FROM kestrel.sandbox.pos_rescued_demo
# MAGIC LIMIT 5

# COMMAND ----------

# MAGIC %md ## 6. What the new column tells Tom

# COMMAND ----------

# MAGIC %sql
# MAGIC SELECT checkout_type,
# MAGIC        COUNT(DISTINCT txn_id)                          AS baskets,
# MAGIC        SUM(CAST(line_total AS DECIMAL(10,2)))          AS net_sales
# MAGIC FROM kestrel.bronze.pos_transactions
# MAGIC WHERE delivered = '2026-10-05' AND is_void = 'N'
# MAGIC GROUP BY checkout_type

# COMMAND ----------

# MAGIC %md
# MAGIC ## What we learned
# MAGIC - A declared schema on CSV is matched **by position**. A column inserted mid-file shifts every value, silently.
# MAGIC - Auto Loader reads **by header name**: it stops on a new column, saves the schema, and resumes.
# MAGIC - Delta refuses the new column until we allow it with `mergeSchema`. Older rows show NULL.
# MAGIC - With a fixed schema, `rescuedDataColumn` keeps unknown columns as JSON instead.
# MAGIC - Sunday 4 October: 41.8% of baskets used self-checkout.


# COMMAND ----------

# MAGIC %md
# MAGIC ## Homework
# MAGIC Tom's next question: **which store format uses self-checkout the most?**
# MAGIC For Sunday 4 October's trading (`delivered = '2026-10-05'`), join `kestrel.bronze.pos_transactions` to the stores reference file `REFERENCE/stores/stores_2026-09-23.csv` on `store_id` (read it with a header and no schema inference, so `0001` keeps its zeros). Keep `is_void = 'N'` lines, as in section 6, and count **baskets** (distinct `txn_id`), not lines.
# MAGIC
# MAGIC Which format has the highest self-checkout share of baskets, and what is it?
# MAGIC
# MAGIC Put your answer in the comments. The answer opens the next episode.

# COMMAND ----------

# Your answer here
