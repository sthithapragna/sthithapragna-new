# Databricks notebook source
# MAGIC %md
# MAGIC # Stores plus online, by day
# MAGIC **Asked by:** Grace Liu, for the board. Web orders are stamped in UTC; the tills in UK local time.
# MAGIC Kestrel's business day is the **UK calendar day**.

# COMMAND ----------

# MAGIC %run ./_config

# COMMAND ----------

# MAGIC %md
# MAGIC ## Episode 19's homework: the replay, going live on 18 September

# COMMAND ----------

# MAGIC %sql
# MAGIC WITH runs AS (
# MAGIC   SELECT go_live, delivered, delivered <= go_live AS first_run,
# MAGIC          regexp_replace(element_at(split(_source_file, '/'), -1), '_resend', '') AS logical_file
# MAGIC   FROM kestrel.bronze.pos_transactions
# MAGIC   CROSS JOIN (VALUES ('2026-09-17'), ('2026-09-18')) AS g(go_live)
# MAGIC   WHERE txn_id <> 'txn_id' AND delivered <= '2026-10-05')
# MAGIC SELECT go_live, COUNT(*) AS rows_,
# MAGIC        count_if(logical_file = 'pos_SCO_2026-09-16.csv') AS scotland_16_sep_lines
# MAGIC FROM (SELECT *, MIN(delivered) OVER (PARTITION BY go_live, first_run, logical_file) AS first_delivery
# MAGIC       FROM runs)
# MAGIC WHERE delivered = first_delivery
# MAGIC GROUP BY go_live ORDER BY go_live

# COMMAND ----------

from pyspark.sql import functions as F, Window

BRONZE_WEB = f"{BRONZE}.ecom_order_events"
BRONZE_WEB_CHECKPOINT = f"{CHECKPOINTS}/bronze_ecom_order_events"
SILVER_WEB = f"{SILVER}.web_orders"
SILVER_SALES = f"{SILVER}.sales_lines"

# COMMAND ----------

# MAGIC %md ## 1. Bronze for web events: Auto Loader, as in episode 17

# COMMAND ----------

(spark.readStream
    .format("cloudFiles")
    .option("cloudFiles.format", "json")
    .option("cloudFiles.schemaLocation", f"{BRONZE_WEB_CHECKPOINT}/_schema")
    .load(ECOM)
    .select("*",
            F.col("_metadata.file_path").alias("_source_file"),
            F.current_timestamp().alias("_ingested_at"))
    .writeStream
    .option("checkpointLocation", BRONZE_WEB_CHECKPOINT)
    .option("mergeSchema", "true")
    .trigger(availableNow=True)
    .toTable(BRONZE_WEB)
    .awaitTermination())

# COMMAND ----------

# MAGIC %sql
# MAGIC SELECT COUNT(*) AS events, COUNT(DISTINCT _source_file) AS files FROM kestrel.bronze.ecom_order_events

# COMMAND ----------

# MAGIC %sql
# MAGIC DESCRIBE TABLE kestrel.bronze.ecom_order_events

# COMMAND ----------

# MAGIC %md ## 2. Silver: one row per order, with the instant in UTC and the date in UK time

# COMMAND ----------

def build_web_orders(bronze_events):
    events = bronze_events.withColumn(
        "event_ts_utc",
        F.to_timestamp_ntz(F.regexp_replace("event_ts", "Z$", ""), F.lit("yyyy-MM-dd'T'HH:mm:ss.SSS")))
    created = (events.filter(F.col("event_type") == "CREATED")
               .select("order_id", "channel", "app_version",
                       F.expr("customer:loyalty_id").cast("bigint").alias("loyalty_id"),
                       F.expr("delivery:type").alias("delivery_type"),
                       F.expr("delivery:store_id").alias("fulfilment_store_id"),
                       F.expr("payment:amount").cast("decimal(10,2)").alias("order_value"),
                       F.expr("json_array_length(items)").alias("item_lines"),
                       F.col("event_ts_utc").alias("created_ts_utc")))
    newest_first = Window.partitionBy("order_id").orderBy(F.desc("event_ts_utc"))
    latest = (events.withColumn("rn", F.row_number().over(newest_first)).filter("rn = 1")
              .select("order_id",
                      F.col("event_type").alias("latest_status"),
                      F.col("event_ts_utc").alias("latest_event_ts_utc")))
    return created.join(latest, "order_id")

build_web_orders(spark.table(BRONZE_WEB)).write.mode("overwrite").saveAsTable(SILVER_WEB)
display(spark.table(SILVER_WEB).groupBy("latest_status").count().orderBy(F.desc("count")))

# COMMAND ----------

# MAGIC %md ## 3. Grace's first attempt: web orders per day

# COMMAND ----------

display(spark.table(SILVER_WEB)
        .withColumn("order_date", F.to_date("created_ts_utc"))
        .filter(F.col("order_date").between("2026-09-04", "2026-09-06"))
        .groupBy("order_date").agg(F.count("*").alias("orders"), F.sum("order_value").alias("value"))
        .orderBy("order_date"))

# COMMAND ----------

# MAGIC %md
# MAGIC The web platform's own report (UK time) says **Saturday 5 September: 1,812 orders**.

# COMMAND ----------

display(spark.table(SILVER_WEB)
        .filter(F.col("order_id") == "W2026090401319")
        .select("order_id", "created_ts_utc", "order_value", "latest_status"))

# COMMAND ----------

# MAGIC %md ## 4. The fix: the business date, in UK time

# COMMAND ----------

def add_uk_business_date(orders):
    return (orders
            .withColumn("created_ts_uk",
                        F.convert_timezone(F.lit("UTC"), F.lit("Europe/London"), "created_ts_utc"))
            .withColumn("order_date", F.to_date("created_ts_uk")))

(build_web_orders(spark.table(BRONZE_WEB))          # rebuilt from bronze, as silver always is
    .transform(add_uk_business_date)
    .write.mode("overwrite").option("overwriteSchema", "true")
    .saveAsTable(SILVER_WEB))

display(spark.table(SILVER_WEB)
        .filter(F.col("order_id") == "W2026090401319")
        .select("order_id", "created_ts_utc", "created_ts_uk", "order_date", "order_value"))

# COMMAND ----------

display(spark.table(SILVER_WEB)
        .filter(F.col("order_date").between("2026-09-04", "2026-09-06"))
        .groupBy("order_date").agg(F.count("*").alias("orders"), F.sum("order_value").alias("value"))
        .orderBy("order_date"))

# COMMAND ----------

# MAGIC %sql
# MAGIC SELECT 'by UTC date' AS dated, COUNT(*) AS orders, SUM(order_value) AS value
# MAGIC FROM kestrel.silver.web_orders WHERE to_date(created_ts_utc) BETWEEN '2026-09-01' AND '2026-09-30'
# MAGIC UNION ALL
# MAGIC SELECT 'by UK date', COUNT(*), SUM(order_value)
# MAGIC FROM kestrel.silver.web_orders WHERE order_date BETWEEN '2026-09-01' AND '2026-09-30'

# COMMAND ----------

# MAGIC %sql
# MAGIC SELECT COUNT(*) AS orders_on_a_different_day
# MAGIC FROM kestrel.silver.web_orders
# MAGIC WHERE to_date(created_ts_utc) <> order_date

# COMMAND ----------

# MAGIC %md ## 5. The tills: why silver keeps them in UK time

# COMMAND ----------

till = spark.table(SILVER_SALES)
moved = till.filter(
    F.to_date(F.convert_timezone(F.lit("Europe/London"), F.lit("UTC"), "txn_ts_local")) != F.col("trading_date"))
display(moved.agg(F.count("*").alias("lines"),
                  F.countDistinct("txn_id").alias("baskets"),
                  F.countDistinct("store_id").alias("stores"),
                  F.sum(F.when(~F.col("is_void"), F.col("line_total"))).alias("net_sales")))

# COMMAND ----------

# MAGIC %md ## 6. Grace's answer: stores plus online, by UK day

# COMMAND ----------

# MAGIC %sql
# MAGIC WITH stores AS (
# MAGIC   SELECT trading_date AS day, SUM(line_total) AS store_net_sales
# MAGIC   FROM kestrel.silver.sales_lines WHERE NOT is_void GROUP BY trading_date),
# MAGIC online AS (
# MAGIC   SELECT order_date AS day, SUM(order_value) AS online_orders_placed
# MAGIC   FROM kestrel.silver.web_orders GROUP BY order_date)
# MAGIC SELECT day, store_net_sales, online_orders_placed, store_net_sales + online_orders_placed AS total
# MAGIC FROM stores JOIN online USING (day)
# MAGIC WHERE day BETWEEN '2026-09-04' AND '2026-09-06'
# MAGIC ORDER BY day

# COMMAND ----------

# MAGIC %sql
# MAGIC COMMENT ON TABLE kestrel.silver.web_orders IS
# MAGIC   'One row per web or app order. created_ts_utc is the instant (UTC); order_date is the UK business date. latest_status as at the latest delivery.'

# COMMAND ----------

# MAGIC %md
# MAGIC ## Answer for Grace
# MAGIC Days are **UK calendar days**. Web orders are dated by converting their UTC timestamp to Europe/London first.
# MAGIC Saturday 5 September: stores 310,208.06 + online orders placed 158,497.28 = **468,705.34**.
# MAGIC Online is *orders placed* (by value, including any later cancelled): the definition is written next to the number.


# COMMAND ----------

# MAGIC %md
# MAGIC ## Homework
# MAGIC The web team wants **September's busiest day for web and app orders**.
# MAGIC Using `kestrel.silver.web_orders`, and counting every order placed (cancelled ones included), which day in September had the **most orders** by Kestrel's business day, and how many?
# MAGIC
# MAGIC Put your answer in the comments. The answer opens the next episode.

# COMMAND ----------

# Your answer here
