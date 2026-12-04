# Databricks notebook source
# MAGIC %md
# MAGIC # Episode 24: homework

# COMMAND ----------

# MAGIC %run ./_config

# COMMAND ----------

# MAGIC %md
# MAGIC ## Episode 23's homework: joining dim_product on sku

# COMMAND ----------

# MAGIC %sql
# MAGIC WITH sept AS (
# MAGIC   SELECT * FROM kestrel.gold.fact_sales_line
# MAGIC   WHERE NOT is_void AND trading_date BETWEEN '2026-09-01' AND '2026-09-30')
# MAGIC SELECT 'on product_key' AS joined, COUNT(*) AS rows_, SUM(s.line_total) AS net_sales
# MAGIC FROM sept s LEFT JOIN kestrel.gold.dim_product p ON p.product_key = s.product_key
# MAGIC UNION ALL
# MAGIC SELECT 'on sku', COUNT(*), SUM(s.line_total)
# MAGIC FROM sept s LEFT JOIN kestrel.gold.dim_product p ON p.sku = s.sku

# COMMAND ----------

# MAGIC %md
# MAGIC ## Homework
# MAGIC Imagine tonight's run of **Kestrel lakehouse** goes wrong in exactly one place: **`silver_web_orders` fails**, and every other task's code is fine. Every task uses the default *Run if: All succeeded*.
# MAGIC
# MAGIC **Which of the other seven tasks still run, and which don't?**
# MAGIC
# MAGIC Hint: follow the arrows in the job's graph, from `silver_web_orders` onwards.
# MAGIC
# MAGIC Put your answer in the comments. The answer is at the start of episode 25.

# COMMAND ----------

# Your answer here
