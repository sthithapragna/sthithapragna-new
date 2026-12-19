# Databricks notebook source
# MAGIC %md
# MAGIC # Season 2 review
# MAGIC **Grace:** where exactly did Kensington's 19,721.53 on 1 September come from?
# MAGIC **Dan Mercer (DPO):** everyone who asked to be forgotten: are they gone from the lakehouse?

# COMMAND ----------

# MAGIC %run ./_config

# COMMAND ----------

# MAGIC %md
# MAGIC ## Episode 26's homework: when plus one hour first goes wrong

# COMMAND ----------

# MAGIC %sql
# MAGIC SELECT MIN(ts) AS first_wrong_business_date
# MAGIC FROM (SELECT explode(sequence(TIMESTAMP_NTZ'2026-09-01 00:00:00', TIMESTAMP_NTZ'2026-12-31 23:59:00',
# MAGIC                               INTERVAL 1 MINUTE)) AS ts)
# MAGIC WHERE to_date(convert_timezone('UTC', 'Europe/London', ts)) <> to_date(ts + INTERVAL 1 HOUR)

# COMMAND ----------

from pyspark.sql import functions as F

# COMMAND ----------

# MAGIC %md ## Grace's question: five hops

# COMMAND ----------

# MAGIC %sql
# MAGIC -- Hop 1: gold
# MAGIC SELECT st.store_name, f.trading_date,
# MAGIC        SUM(f.line_total) AS net_sales,
# MAGIC        COUNT(DISTINCT f._source_file) AS source_files, MIN(f._source_file) AS source_file
# MAGIC FROM kestrel.gold.fact_sales_line f
# MAGIC JOIN kestrel.gold.dim_store st USING (store_key)
# MAGIC WHERE f.store_id = '0001' AND f.trading_date = '2026-09-01' AND NOT f.is_void
# MAGIC GROUP BY st.store_name, f.trading_date

# COMMAND ----------

# MAGIC %sql
# MAGIC -- Hop 2: silver
# MAGIC SELECT _logical_file, delivered, COUNT(*) AS lines,
# MAGIC        SUM(CASE WHEN NOT is_void THEN line_total END) AS net_sales
# MAGIC FROM kestrel.silver.sales_lines
# MAGIC WHERE store_id = '0001' AND trading_date = '2026-09-01'
# MAGIC GROUP BY _logical_file, delivered

# COMMAND ----------

# MAGIC %sql
# MAGIC -- Hop 3: bronze
# MAGIC SELECT _source_file, delivered, _ingested_at, COUNT(*) AS rows_
# MAGIC FROM kestrel.bronze.pos_transactions
# MAGIC WHERE _source_file LIKE '%/pos_LON_2026-09-01.csv' AND store_id = '0001'
# MAGIC GROUP BY _source_file, delivered, _ingested_at

# COMMAND ----------

# Hop 4: the raw file in landing
print(dbutils.fs.head(f"{POS}/delivered=2026-09-02/pos_LON_2026-09-01.csv", 400))

# COMMAND ----------

# MAGIC %md
# MAGIC Hop 5: the Z report for Kestrel Kensington Superstore, 1 September 2026: **19,721.53**

# COMMAND ----------

# MAGIC %md ## Dan's question: are the erased members gone?

# COMMAND ----------

erasures = (spark.read.schema("op STRING, member_id BIGINT").json(CRM_CHANGES)
            .filter(F.col("op") == "d").select("member_id").distinct())
erased_cards = (spark.read.option("header", True).csv(CRM_EXPORT)
                .select(F.col("member_id").cast("bigint").alias("member_id"), "card_no")
                .join(erasures, "member_id"))
print(erasures.count(), "erasure requests;", erased_cards.count(), "of them have a card number")
erased_cards.createOrReplaceTempView("e27_erased_cards")

# COMMAND ----------

# MAGIC %sql
# MAGIC SELECT 'gold.fact_sales_line' AS layer, COUNT(*) AS lines, COUNT(DISTINCT txn_id) AS baskets, COUNT(DISTINCT card_no) AS people
# MAGIC FROM kestrel.gold.fact_sales_line WHERE card_no IN (SELECT card_no FROM e27_erased_cards)
# MAGIC UNION ALL
# MAGIC SELECT 'silver.sales_lines', COUNT(*), COUNT(DISTINCT txn_id), COUNT(DISTINCT card_no)
# MAGIC FROM kestrel.silver.sales_lines WHERE card_no IN (SELECT card_no FROM e27_erased_cards)
# MAGIC UNION ALL
# MAGIC SELECT 'bronze.pos_transactions', COUNT(*), COUNT(DISTINCT txn_id), COUNT(DISTINCT regexp_replace(loyalty_card_no, ' ', ''))
# MAGIC FROM kestrel.bronze.pos_transactions
# MAGIC WHERE regexp_replace(loyalty_card_no, ' ', '') IN (SELECT card_no FROM e27_erased_cards)

# COMMAND ----------

# MAGIC %md
# MAGIC ## Answers
# MAGIC **Grace:** gold, silver, bronze, the landing file and the Z report all agree: 19,721.53, from `pos_LON_2026-09-01.csv`,
# MAGIC delivered 2 September.
# MAGIC
# MAGIC **Dan:** not yet. The members table can delete erased members (episode 12), but their card numbers remain on
# MAGIC 655 till lines (152 baskets, 141 people) in bronze, silver and gold, and in the landing files. Known gap, with a plan:
# MAGIC identifiers out of facts, erasure as a pipeline step, retention for landing and bronze (Seasons 3 and 6).
