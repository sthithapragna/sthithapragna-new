# Databricks notebook source
# MAGIC %md
# MAGIC # Backfill drill: rebuild 14 to 20 September in silver
# MAGIC **Asked by:** Meera Shah. Prove we can rebuild any week of silver from bronze, and get exactly the same answer.

# COMMAND ----------

# MAGIC %run ./_config

# COMMAND ----------

# MAGIC %md
# MAGIC ## Episode 24's homework: one failed task
# MAGIC This reads the real job's task graph and follows it downstream from `silver_web_orders`.

# COMMAND ----------

from databricks.sdk import WorkspaceClient

w = WorkspaceClient()
job = next(iter(w.jobs.list(name="Kestrel lakehouse")))
tasks = w.jobs.get(job_id=job.job_id).settings.tasks
needs = {t.task_key: {d.task_key for d in (t.depends_on or [])} for t in tasks}

blocked = {"silver_web_orders"}            # the failed task, then everything downstream of it
while more := {t for t, deps in needs.items() if deps & blocked} - blocked:
    blocked |= more
print("still run:", sorted(set(needs) - blocked))
print("upstream failed, not run:", sorted(blocked - {"silver_web_orders"}))

# COMMAND ----------

from pyspark.sql import functions as F, Window

BRONZE_TABLE = f"{BRONZE}.pos_transactions"
SILVER_TABLE = f"{SILVER}.sales_lines"
CHECKSUM_TABLE = f"{CATALOG}.sandbox.silver_day_checksum"
WINDOW = "trading_date BETWEEN '2026-09-14' AND '2026-09-20'"

# COMMAND ----------

# MAGIC %md ## Silver's own logic, exactly as in pipeline/P04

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

def new_rows_for_silver(bronze_rows, target_table, session):
    rows = first_delivery_only(conform(bronze_rows))
    if session.catalog.tableExists(target_table):
        seen = session.table(target_table).select("_logical_file").distinct()
        rows = rows.join(seen, on="_logical_file", how="left_anti")
    return rows.select(*SILVER_COLUMNS)

# COMMAND ----------

# MAGIC %md ## Step 1: checksum, before touching anything

# COMMAND ----------

def day_checksum():
    return (spark.table(SILVER_TABLE)
            .groupBy("trading_date")
            .agg(F.count("*").alias("lines"),
                 F.sum(F.when(~F.col("is_void"), F.col("line_total"))).alias("net_sales")))

day_checksum().write.mode("overwrite").saveAsTable(CHECKSUM_TABLE)

def compare_to_checksum():
    before = spark.table(CHECKSUM_TABLE).alias("b")
    now = day_checksum().alias("n")
    return (before.join(now, F.col("b.trading_date") == F.col("n.trading_date"), "full_outer")
            .select(F.coalesce("b.trading_date", "n.trading_date").alias("trading_date"),
                    F.col("b.lines").alias("lines_before"), F.col("n.lines").alias("lines_now"),
                    F.col("b.net_sales").alias("net_before"), F.col("n.net_sales").alias("net_now"))
            .filter(~F.col("lines_before").eqNullSafe(F.col("lines_now")) |
                    ~F.col("net_before").eqNullSafe(F.col("net_now")))
            .orderBy("trading_date"))

print(spark.table(SILVER_TABLE).count(), "rows in silver")

# COMMAND ----------

# MAGIC %md ## The colleague's runbook

# COMMAND ----------

spark.sql(f"DELETE FROM {SILVER_TABLE} WHERE {WINDOW}")                                   # step 2: by trading date

reprocess = spark.table(BRONZE_TABLE).filter(F.col("delivered").between("2026-09-14", "2026-09-20"))   # step 3: by delivery date
new_rows_for_silver(reprocess, SILVER_TABLE, spark).write.mode("append").saveAsTable(SILVER_TABLE)      # step 4
print(spark.table(SILVER_TABLE).count(), "rows in silver")

# COMMAND ----------

display(compare_to_checksum())

# COMMAND ----------

# Two calendars: trading day against delivery day.
# The runbook has just deleted the 20th from silver, so build the same rows from bronze with silver's own rules.
lineage = first_delivery_only(conform(spark.table(BRONZE_TABLE)))
display(lineage.filter(F.col("trading_date").isin("2026-09-12", "2026-09-20"))
              .groupBy("trading_date", "delivered")
              .agg(F.countDistinct("_source_file").alias("files"), F.count("*").alias("lines"))
              .orderBy("trading_date", "delivered"))

# COMMAND ----------

# MAGIC %md ## Undo it (episode 11)

# COMMAND ----------

history = spark.sql(f"DESCRIBE HISTORY {SILVER_TABLE}")
v_delete = history.filter(F.col("operation") == "DELETE").agg(F.max("version")).first()[0]
try:
    spark.sql(f"RESTORE TABLE {SILVER_TABLE} TO VERSION AS OF {v_delete - 1}")
    print("restored to version", v_delete - 1)
except Exception as e:
    if "BEYOND_DELETED_FILE_RETENTION" not in str(e):
        raise
    # The version before the DELETE is older than the table's 7-day file retention, so RESTORE can't reach it.
    print(f"Version {v_delete - 1} is older than the 7-day retention: skip to the proper backfill, which rebuilds the window from bronze.")
display(compare_to_checksum())

# COMMAND ----------

# MAGIC %md ## The backfill, done properly: one calendar, one atomic step

# COMMAND ----------

def backfill_silver(window_condition):
    rows = (first_delivery_only(conform(spark.table(BRONZE_TABLE)))
            .filter(F.expr(window_condition))
            .select(*SILVER_COLUMNS))
    if rows.isEmpty():
        raise ValueError(f"No rows for {window_condition}: refusing to replace them with nothing.")
    (rows.write.mode("overwrite")
         .option("replaceWhere", window_condition)
         .saveAsTable(SILVER_TABLE))

backfill_silver(WINDOW)
display(compare_to_checksum())

# COMMAND ----------

backfill_silver(WINDOW)          # run it again: still no differences
display(compare_to_checksum())

# COMMAND ----------

# MAGIC %sql
# MAGIC DESCRIBE HISTORY kestrel.silver.sales_lines LIMIT 5

# COMMAND ----------

# MAGIC %md
# MAGIC ## Then: run the "Kestrel lakehouse" job, so gold is rebuilt from silver and the checks run.
# MAGIC
# MAGIC ## Answer for Meera
# MAGIC Silver can be rebuilt for any trading-date window from bronze, with `replaceWhere` on `trading_date`, in one atomic
# MAGIC step. The drill for 14 to 20 September reproduced every day exactly, twice. The old runbook (delete by trading date,
# MAGIC reload by delivery date) lost Sunday 20 September (56,485 lines, 210,091.28) and is retired.


# COMMAND ----------

# MAGIC %md
# MAGIC ## Homework
# MAGIC The colleague's runbook (delete by **trading date**, reload by **delivery date**) lost Sunday 20 September. Suppose it had been run for **7 to 13 September** instead: delete trading dates 7 to 13, reload bronze deliveries 7 to 13.
# MAGIC
# MAGIC **Which trading days would come back short, and by how many lines?**
# MAGIC
# MAGIC Don't run the runbook again. Silver's `trading_date` and `delivered` columns are enough.
# MAGIC
# MAGIC Put your answer in the comments. The answer is at the start of episode 26.

# COMMAND ----------

# Your answer here
