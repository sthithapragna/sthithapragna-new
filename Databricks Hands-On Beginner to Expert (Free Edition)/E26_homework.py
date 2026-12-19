# Databricks notebook source
# MAGIC %md
# MAGIC # Episode 26: homework

# COMMAND ----------

# MAGIC %run ./_config

# COMMAND ----------

# MAGIC %md
# MAGIC ## Episode 25's homework: the runbook, a week earlier

# COMMAND ----------

# MAGIC %sql
# MAGIC -- What the runbook for 7 to 13 September would lose: rows in the window delivered outside it
# MAGIC SELECT trading_date, delivered, COUNT(*) AS lines_lost,
# MAGIC        SUM(CASE WHEN NOT is_void THEN line_total END) AS net_sales_lost
# MAGIC FROM kestrel.silver.sales_lines
# MAGIC WHERE trading_date BETWEEN '2026-09-07' AND '2026-09-13'
# MAGIC   AND delivered NOT BETWEEN '2026-09-07' AND '2026-09-13'
# MAGIC GROUP BY trading_date, delivered
# MAGIC ORDER BY trading_date

# COMMAND ----------

# MAGIC %md
# MAGIC ## Homework
# MAGIC The colleague's change, `F.col("created_ts_utc") + F.expr("INTERVAL 1 HOUR")`, passed on every real order, because they were all placed in British Summer Time.
# MAGIC
# MAGIC **What is the very first moment, in UTC, at which it would give an order the wrong UK business date (`order_date`)?** Not the wrong time: the wrong date.
# MAGIC
# MAGIC Hint: compare it with `convert_timezone('UTC', 'Europe/London', ...)`, minute by minute.
# MAGIC
# MAGIC Put your answer in the comments. The answer is at the start of episode 27.

# COMMAND ----------

# Your answer here
