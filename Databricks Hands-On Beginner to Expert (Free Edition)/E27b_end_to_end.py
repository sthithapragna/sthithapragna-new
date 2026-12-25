# Databricks notebook source
# MAGIC %md
# MAGIC # Season 2 bonus: end to end, incremental gold, history, erasure and schema drift
# MAGIC Four viewers' questions: how all the landing files fit together and where web orders belong in gold; how to
# MAGIC stop rebuilding gold from scratch without losing late-arriving data; how to erase a shopper properly; and how to
# MAGIC handle schema drift in a plain batch read, without Auto Loader.
# MAGIC
# MAGIC 1. Where every landing file goes
# MAGIC 2. A second fact table: web order lines
# MAGIC 3. Two facts, one set of dimensions: online share by category
# MAGIC 4. Incremental gold: rebuild only the trading days a delivery touched
# MAGIC 5. A store that arrives late: the first draft, a repair, and inferred members
# MAGIC 6. Product history when an older snapshot arrives late
# MAGIC 7. Promotions as they were known on the day
# MAGIC 8. Erasure: deleting isn't erasing, and tokens
# MAGIC 9. Schema drift without Auto Loader: read by header, evolve or rescue, never load a file twice
# MAGIC
# MAGIC Needs Season 2's tables (episodes 16 to 26). Every number is pinned to September, or replayed from fixed
# MAGIC delivery dates, so it doesn't matter how many deliveries you've run since. Writes `silver.web_order_lines`,
# MAGIC `gold.fact_web_order_line`, and practice tables in `sandbox` (all dropped at the end). Nothing in landing,
# MAGIC bronze, or Season 2's silver and gold star is changed.

# COMMAND ----------

# MAGIC %run ./_config

# COMMAND ----------

import datetime as dt
import os
import sys
from functools import reduce
from pyspark.sql import functions as F, Window

def _this_notebook_folder():
    """The folder this notebook lives in. Serverless doesn't guarantee the working directory, so ask for it."""
    try:
        path = dbutils.notebook.entry_point.getDbutils().notebook().getContext().notebookPath().get()
        return "/Workspace" + os.path.dirname(path)
    except Exception:
        return os.getcwd()

PIPELINE_FOLDER = os.path.join(_this_notebook_folder(), "pipeline")   # episode 24's job folder
if PIPELINE_FOLDER not in sys.path:
    sys.path.insert(0, PIPELINE_FOLDER)

from kestrel_transforms import promo_day                              # episode 23's rule, tested in episode 26
promo_day(spark.table(f"{SILVER}.promotions")).createOrReplaceTempView("promo_day")

# COMMAND ----------

# MAGIC %md ## 1. Where every landing file goes

# COMMAND ----------

display(spark.sql(f"""
    SELECT table_schema AS layer, array_sort(collect_list(table_name)) AS tables
    FROM {CATALOG}.information_schema.tables
    WHERE table_schema IN ('bronze', 'silver', 'gold', 'sandbox')
    GROUP BY table_schema
    ORDER BY array_position(array('bronze', 'silver', 'gold', 'sandbox'), table_schema)"""))

# COMMAND ----------

# MAGIC %md
# MAGIC ## 2. A second fact table: web order lines
# MAGIC `silver.web_orders` is one row per order. A fact for sales by product needs one row per item, so first
# MAGIC silver gets the items. They're in each order's CREATED event, as JSON text.

# COMMAND ----------

spark.sql(f"""
    CREATE OR REPLACE TABLE {SILVER}.web_order_lines
    COMMENT 'One row per item on a web or app order, from its CREATED event. unit_price arrives as a number, or as text from app 5.2, so it is read as text and cast.'
    AS
    SELECT o.order_id,
           pos + 1                                         AS line_no,
           item.sku                                        AS sku,
           item.qty                                        AS qty,
           CAST(item.unit_price AS DECIMAL(10,2))          AS unit_price,
           CAST(item.qty * CAST(item.unit_price AS DECIMAL(10,2)) AS DECIMAL(12,2)) AS line_value
    FROM {BRONZE}.ecom_order_events o
    LATERAL VIEW posexplode(
        from_json(o.items, 'ARRAY<STRUCT<sku: STRING, qty: INT, unit_price: STRING>>')) li AS pos, item
    WHERE o.event_type = 'CREATED'""")

# COMMAND ----------

# Reconcile September: the lines must add up to the orders, order by order.
display(spark.sql(f"""
    WITH sept AS (
        SELECT o.order_id, o.order_value, COUNT(*) AS lines, SUM(l.line_value) AS lines_value
        FROM {SILVER}.web_orders o
        JOIN {SILVER}.web_order_lines l ON l.order_id = o.order_id
        WHERE o.order_date BETWEEN '2026-09-01' AND '2026-09-30'
        GROUP BY o.order_id, o.order_value)
    SELECT COUNT(*)                                  AS orders,
           SUM(lines)                                AS order_lines,
           SUM(order_value)                          AS order_value,
           SUM(lines_value)                          AS lines_value,
           count_if(lines_value <> order_value)      AS orders_that_dont_add_up
    FROM sept"""))

# COMMAND ----------

spark.sql(f"""
    CREATE OR REPLACE TABLE {GOLD}.fact_web_order_line
    COMMENT 'One row per item on a web or app order, dated by the UK business day it was placed. store_key is the store that fulfils it. Every status is kept: filter latest_status. Rebuilt from silver each run. Unmatched keys = -1.'
    AS
    SELECT CAST(date_format(o.order_date, 'yyyyMMdd') AS INT) AS date_key,
           COALESCE(st.store_key, -1)  AS store_key,
           COALESCE(p.product_key, -1) AS product_key,
           o.order_id, l.line_no, o.channel, o.delivery_type, o.latest_status,
           l.qty, l.unit_price, l.line_value,
           o.order_date, o.fulfilment_store_id AS store_id, l.sku
    FROM {SILVER}.web_order_lines l
    JOIN {SILVER}.web_orders o ON o.order_id = l.order_id
    LEFT JOIN {GOLD}.dim_store st ON st.store_id = o.fulfilment_store_id
    LEFT JOIN {GOLD}.dim_product p
      ON  p.sku = l.sku AND o.order_date >= p.valid_from AND (p.valid_to IS NULL OR o.order_date < p.valid_to)""")

display(spark.sql(f"""
    SELECT COUNT(*) AS september_lines, SUM(line_value) AS september_value,
           count_if(store_key = -1) AS unknown_store, count_if(product_key = -1) AS unknown_product
    FROM {GOLD}.fact_web_order_line
    WHERE order_date BETWEEN '2026-09-01' AND '2026-09-30'"""))

# COMMAND ----------

# MAGIC %md
# MAGIC ## 3. Two facts, one set of dimensions
# MAGIC Grace asks what share of each category sells online. Add up each fact on its own, at the same grain
# MAGIC (category), then join the two results. Never join two facts to each other directly: episode 23's fan-out.

# COMMAND ----------

display(spark.sql(f"""
    WITH in_store AS (
        SELECT p.category, SUM(f.line_total) AS in_store
        FROM {GOLD}.fact_sales_line f
        JOIN {GOLD}.dim_product p ON p.product_key = f.product_key
        JOIN {GOLD}.dim_date d    ON d.date_key = f.date_key
        WHERE NOT f.is_void AND d.month_key = 202609
        GROUP BY p.category),
    online AS (
        SELECT p.category, SUM(w.line_value) AS online
        FROM {GOLD}.fact_web_order_line w
        JOIN {GOLD}.dim_product p ON p.product_key = w.product_key
        JOIN {GOLD}.dim_date d    ON d.date_key = w.date_key
        WHERE w.latest_status <> 'CANCELLED' AND d.month_key = 202609
        GROUP BY p.category)
    SELECT category, in_store, COALESCE(online, 0) AS online,
           ROUND(100 * COALESCE(online, 0) / (in_store + COALESCE(online, 0)), 1) AS online_pct
    FROM in_store LEFT JOIN online USING (category)
    ORDER BY online_pct DESC"""))

# COMMAND ----------

# MAGIC %md
# MAGIC ## 4. Incremental gold: rebuild only the days that changed
# MAGIC First, what does one delivery actually change?

# COMMAND ----------

display(spark.sql(f"""
    SELECT delivered, COUNT(*) AS lines, array_sort(collect_set(trading_date)) AS trading_days
    FROM {SILVER}.sales_lines
    WHERE delivered BETWEEN '2026-09-13' AND '2026-09-24'
    GROUP BY delivered
    ORDER BY delivered"""))

# COMMAND ----------

# MAGIC %md
# MAGIC Each delivery touches one or two trading days, so gold only needs those days rebuilt.
# MAGIC To see it work, we **replay** ten deliveries, 15 to 24 September, into practice copies in `sandbox`:
# MAGIC `fact_sales_line_inc`, starting from gold as it was after the 14 September delivery, and `dim_store_inc`,
# MAGIC starting from the 31 August store list. A store list joins the dimension on the morning of its own date.
# MAGIC
# MAGIC In production, "the new rows" are silver rows ingested since the last run (a high-water mark on
# MAGIC `_ingested_at`, or the Delta change data feed). Here they're the rows of each delivery date, and every query
# MAGIC also ignores silver rows delivered after the run being replayed.

# COMMAND ----------

FACT = f"{CATALOG}.sandbox.fact_sales_line_inc"
DIM_STORE = f"{CATALOG}.sandbox.dim_store_inc"
STORE_LISTS = [str(r.snapshot_date) for r in
               spark.table(f"{BRONZE}.ref_stores").select("snapshot_date").distinct().orderBy("snapshot_date").collect()]
REPLAY = [str(dt.date(2026, 9, 15) + dt.timedelta(days=i)) for i in range(10)]     # 15 to 24 September
LOOKUP_KEY = "COALESCE(st.store_key, -1)"     # the first draft: look the key up, as P07 does
HASH_KEY = "xxhash64(s.store_id)"             # the fix: work the key out from the store ID
print("store lists:", STORE_LISTS)
print("replaying deliveries:", REPLAY[0], "to", REPLAY[-1])


def store_list(snapshot_date):
    """One store list, shaped like gold.dim_store, plus is_inferred."""
    return spark.sql(f"""
        SELECT xxhash64(store_id) AS store_key, store_id, store_name, format,
               region_code, region_name, town, is_24h = 'Y' AS is_24h, CAST(open_date AS DATE) AS open_date,
               false AS is_inferred
        FROM {BRONZE}.ref_stores
        WHERE snapshot_date = '{snapshot_date}'""")


def start_dim_store():
    """dim_store as it was before September: the 31 August list, plus the unknown store."""
    unknown = spark.sql("""
        SELECT CAST(-1 AS BIGINT) AS store_key, 'UNKNOWN' AS store_id, 'Unknown store' AS store_name,
               'Unknown' AS format, 'UNK' AS region_code, 'Unknown' AS region_name, 'Unknown' AS town,
               false AS is_24h, CAST(NULL AS DATE) AS open_date, false AS is_inferred""")
    (store_list(STORE_LISTS[0]).unionByName(unknown)
        .write.mode("overwrite").option("overwriteSchema", "true").saveAsTable(DIM_STORE))


def apply_store_list(snapshot_date):
    """SCD Type 1, as episode 21: a new list updates every store it names, and adds new ones."""
    store_list(snapshot_date).createOrReplaceTempView("store_list")
    spark.sql(f"""
        MERGE INTO {DIM_STORE} AS t
        USING store_list AS s
        ON t.store_id = s.store_id
        WHEN MATCHED THEN UPDATE SET *
        WHEN NOT MATCHED THEN INSERT *""")


def fact_rows(as_of, store_key, days=None):
    """P07's fact query, for some trading days (or all), from silver rows delivered by as_of."""
    only_days = "" if days is None else "AND s.trading_date IN (" + ", ".join(f"DATE'{d}'" for d in days) + ")"
    return spark.sql(f"""
        SELECT CAST(date_format(s.trading_date, 'yyyyMMdd') AS INT) AS date_key,
               {store_key}                 AS store_key,
               COALESCE(p.product_key, -1) AS product_key,
               s.txn_id, s.till_id, s.checkout_type, s.txn_type, s.payment_type, s.card_no, s.promo_code,
               pd.promo_id AS applied_promo_id, pd.promo_type,
               s.qty, s.unit_price, s.discount_amt, s.line_total, s.is_void,
               s.trading_date, s.store_id, s.sku, s._source_file
        FROM {SILVER}.sales_lines s
        LEFT JOIN {DIM_STORE} st ON st.store_id = s.store_id
        LEFT JOIN {GOLD}.dim_product p
          ON  p.sku = s.sku AND s.trading_date >= p.valid_from AND (p.valid_to IS NULL OR s.trading_date < p.valid_to)
        LEFT JOIN promo_day pd ON pd.sku = s.sku AND pd.promo_date = s.trading_date
        WHERE s.delivered <= DATE'{as_of}' {only_days}""")


def rebuild_days(days, as_of, store_key):
    """Replace only these trading days in the fact (episode 25's replaceWhere). Returns rows written."""
    if not days:
        return 0
    predicate = "trading_date IN (" + ", ".join(f"DATE'{d}'" for d in days) + ")"
    (fact_rows(as_of, store_key, days)
        .write.mode("overwrite").option("replaceWhere", predicate).saveAsTable(FACT))
    last = spark.sql(f"DESCRIBE HISTORY {FACT} LIMIT 1").first()
    return int(last["operationMetrics"]["numOutputRows"])


def add_inferred_stores(new_rows):
    """A store the dimension doesn't know yet gets a placeholder row now, with the key the fact will use."""
    new_rows.select("store_id").distinct().createOrReplaceTempView("arriving_stores")
    result = spark.sql(f"""
        MERGE INTO {DIM_STORE} AS t
        USING arriving_stores AS s
        ON t.store_id = s.store_id
        WHEN NOT MATCHED THEN INSERT
            (store_key, store_id, store_name, format, region_code, region_name, town, is_24h, open_date, is_inferred)
            VALUES (xxhash64(s.store_id), s.store_id, 'Not yet in the store list', 'Unknown', 'UNK',
                    'Unknown', 'Unknown', false, NULL, true)""")
    return int(result.first()["num_inserted_rows"])


def incremental_run(delivery, store_key, inferred):
    """One morning's gold run: reference first, then only the trading days this delivery touched."""
    if delivery in STORE_LISTS:
        apply_store_list(delivery)
    new_rows = spark.table(f"{SILVER}.sales_lines").filter(F.col("delivered") == delivery)
    added = add_inferred_stores(new_rows) if inferred else 0
    days = [str(r.trading_date) for r in new_rows.select("trading_date").distinct().orderBy("trading_date").collect()]
    written = rebuild_days(days, delivery, store_key)
    solihull = spark.table(DIM_STORE).filter("store_id = '0413'").select("store_name").first()
    return (delivery, ", ".join(days), written, added, solihull.store_name if solihull else "(not in dim_store)")


def replay(store_key, inferred):
    """Gold as after the 14 September delivery, then ten incremental runs."""
    start_dim_store()
    fact_rows("2026-09-14", store_key).write.mode("overwrite").option("overwriteSchema", "true").saveAsTable(FACT)
    log = [incremental_run(d, store_key, inferred) for d in REPLAY]
    return spark.createDataFrame(log, "delivery STRING, days_rebuilt STRING, rows_written BIGINT, "
                                      "stores_inferred INT, solihull_in_dim_store STRING")


def unknown_store_lines():
    return spark.sql(f"""
        SELECT trading_date, COUNT(*) AS lines, SUM(CASE WHEN NOT is_void THEN line_total END) AS net_sales
        FROM {FACT} WHERE store_key = -1 GROUP BY trading_date ORDER BY trading_date""")

# COMMAND ----------

# MAGIC %md ### The first draft: P07's query, run incrementally

# COMMAND ----------

display(replay(LOOKUP_KEY, inferred=False))

# COMMAND ----------

display(unknown_store_lines())

# COMMAND ----------

# MAGIC %md
# MAGIC Solihull (0413) traded from 20 September but only joined the store list on 23 September. A full rebuild
# MAGIC heals that on the next run. An incremental gold never goes back to 20 and 21 September, so those lines stay
# MAGIC on the unknown store for good.
# MAGIC
# MAGIC ## 5. Two fixes for a late-arriving dimension
# MAGIC ### Fix 1: repair. After a dimension changes, re-key only the facts still on -1.

# COMMAND ----------

display(spark.sql(f"""
    MERGE INTO {FACT} AS f
    USING (SELECT store_id, store_key FROM {DIM_STORE} WHERE store_key <> -1) AS d
    ON f.store_key = -1 AND f.store_id = d.store_id
    WHEN MATCHED THEN UPDATE SET f.store_key = d.store_key"""))

# COMMAND ----------

display(unknown_store_lines())

# COMMAND ----------

# MAGIC %md
# MAGIC ### Fix 2: never miss it. Work the key out from the store ID, and add a placeholder (an *inferred member*)
# MAGIC for any store the dimension doesn't know yet. When the store list arrives, its MERGE fills the details in.
# MAGIC Replay the same ten deliveries from the start.

# COMMAND ----------

display(replay(HASH_KEY, inferred=True))

# COMMAND ----------

display(unknown_store_lines())
display(spark.sql(f"SELECT * FROM {DIM_STORE} WHERE store_id = '0413'"))

# COMMAND ----------

# MAGIC %md ### The proof: incremental gold equals a full rebuild, row for row

# COMMAND ----------

display(spark.sql(f"""
    SELECT (SELECT COUNT(*) FROM {FACT}) AS incremental_rows,
           (SELECT COUNT(*) FROM {GOLD}.fact_sales_line WHERE trading_date <= '2026-09-23') AS full_rebuild_rows,
           (SELECT COUNT(*) FROM (SELECT * FROM {FACT}
                                  EXCEPT ALL
                                  SELECT * FROM {GOLD}.fact_sales_line WHERE trading_date <= '2026-09-23')) AS only_incremental,
           (SELECT COUNT(*) FROM (SELECT * FROM {GOLD}.fact_sales_line WHERE trading_date <= '2026-09-23'
                                  EXCEPT ALL
                                  SELECT * FROM {FACT})) AS only_full_rebuild"""))

# COMMAND ----------

# MAGIC %md
# MAGIC ## 6. Product history when an older snapshot arrives late
# MAGIC P06 applies product snapshots one at a time, and only those newer than the newest `valid_from` it holds.
# MAGIC Here's that exact logic, on a practice table, with the two files arriving in the wrong order.

# COMMAND ----------

PRODUCTS_DEMO = f"{CATALOG}.sandbox.products_arrival_demo"

def apply_product_snapshot_p06(snapshot_date, target):
    """P06's apply_product_snapshot, pointed at any target."""
    (spark.table(f"{BRONZE}.ref_products")
        .filter(F.col("snapshot_date") == snapshot_date)
        .select("sku", "product_name", "category", "brand",
                F.col("list_price").cast("decimal(10,2)").alias("list_price"),
                F.col("unit_cost").cast("decimal(10,2)").alias("unit_cost"),
                "snapshot_date")
        .createOrReplaceTempView("arriving_snapshot"))
    spark.sql(f"""
        MERGE INTO {target} AS t
        USING (
            SELECT sku AS merge_key, * FROM arriving_snapshot
            UNION ALL
            SELECT NULL AS merge_key, s.*
            FROM arriving_snapshot s JOIN {target} p
              ON s.sku = p.sku AND p.is_current AND s.list_price <> p.list_price
        ) AS s
        ON t.sku = s.merge_key AND t.is_current
        WHEN MATCHED AND s.list_price <> t.list_price THEN
            UPDATE SET is_current = false, valid_to = s.snapshot_date
        WHEN NOT MATCHED THEN
            INSERT (sku, product_name, category, brand, list_price, unit_cost, valid_from, valid_to, is_current)
            VALUES (s.sku, s.product_name, s.category, s.brand, s.list_price, s.unit_cost,
                    s.snapshot_date, NULL, true)""")

spark.sql(f"CREATE OR REPLACE TABLE {PRODUCTS_DEMO} AS SELECT * FROM {SILVER}.products WHERE 1 = 0")
log = []
for snapshot in ["2026-09-14", "2026-08-31"]:                         # the newer file arrives first
    applied = spark.table(PRODUCTS_DEMO).agg(F.max("valid_from")).first()[0]
    if applied is None or snapshot > str(applied):
        apply_product_snapshot_p06(snapshot, PRODUCTS_DEMO)
        log.append((snapshot, "applied"))
    else:
        log.append((snapshot, f"skipped: older than {applied}"))
display(spark.createDataFrame(log, "snapshot STRING, what_p06_did STRING"))

# COMMAND ----------

display(spark.sql(f"""
    SELECT (SELECT COUNT(*) FROM {PRODUCTS_DEMO})        AS versions,
           (SELECT MIN(valid_from) FROM {PRODUCTS_DEMO}) AS earliest_valid_from,
           COUNT(*)                                      AS lines_1_to_13_sept_with_no_version,
           SUM(CASE WHEN NOT s.is_void THEN s.line_total END) AS their_net_sales
    FROM {SILVER}.sales_lines s
    WHERE s.trading_date BETWEEN '2026-09-01' AND '2026-09-13'
      AND EXISTS (SELECT 1 FROM {PRODUCTS_DEMO} p WHERE p.sku = s.sku)
      AND NOT EXISTS (SELECT 1 FROM {PRODUCTS_DEMO} p
                      WHERE p.sku = s.sku AND s.trading_date >= p.valid_from
                        AND (p.valid_to IS NULL OR s.trading_date < p.valid_to))"""))

# COMMAND ----------

# MAGIC %md
# MAGIC ### The fix: rebuild the history from every snapshot, ordered by snapshot date
# MAGIC Arrival order no longer matters, and a rerun gives the same table. First, one row per SKU per snapshot:
# MAGIC identical copies are dropped, and a SKU with two different rows in one snapshot stops the load.

# COMMAND ----------

def one_row_per_key(rows, keys, what):
    """Identical copies are harmless: keep one. Different rows for one key: stop, and show them."""
    rows = rows.dropDuplicates()
    clashes = (rows.withColumn("_rows", F.count("*").over(Window.partitionBy(*keys)))
                   .filter("_rows > 1").drop("_rows"))
    if not clashes.isEmpty():
        clashes.orderBy(*keys).show(20, truncate=False)
        raise ValueError(f"{what}: {clashes.select(*keys).distinct().count()} key(s) arrive with different values.")
    return rows


def product_history():
    """SCD Type 2 on list_price, rebuilt from every product snapshot in bronze."""
    snapshots = spark.table(f"{BRONZE}.ref_products").select(
        "sku", "product_name", "category", "brand",
        F.col("list_price").cast("decimal(10,2)").alias("list_price"),
        F.col("unit_cost").cast("decimal(10,2)").alias("unit_cost"),
        "snapshot_date")
    one_row_per_key(snapshots, ["snapshot_date", "sku"], "product snapshots").createOrReplaceTempView("product_snapshots")
    return spark.sql("""
        WITH changes AS (
            SELECT *, LAG(list_price) OVER (PARTITION BY sku ORDER BY snapshot_date) AS previous_price
            FROM product_snapshots),
        versions AS (
            SELECT sku, product_name, category, brand, list_price, unit_cost, snapshot_date AS valid_from
            FROM changes
            WHERE previous_price IS NULL OR previous_price <> list_price)
        SELECT sku, product_name, category, brand, list_price, unit_cost, valid_from,
               LEAD(valid_from) OVER (PARTITION BY sku ORDER BY valid_from)            AS valid_to,
               LEAD(valid_from) OVER (PARTITION BY sku ORDER BY valid_from) IS NULL    AS is_current
        FROM versions""")

product_history().createOrReplaceTempView("product_history")
display(spark.sql(f"""
    SELECT (SELECT COUNT(*) FROM product_history) AS rebuilt_versions,
           (SELECT COUNT(*) FROM {SILVER}.products) AS silver_products,
           (SELECT COUNT(*) FROM (SELECT * FROM product_history EXCEPT ALL SELECT * FROM {SILVER}.products)) AS only_rebuilt,
           (SELECT COUNT(*) FROM (SELECT * FROM {SILVER}.products EXCEPT ALL SELECT * FROM product_history)) AS only_silver"""))

# COMMAND ----------

# MAGIC %md
# MAGIC ## 7. Promotions as they were known on the day
# MAGIC Kestrel has one promotions file so far. This makes a second one, **as a view only**: dated 1 October, listing
# MAGIC only the promotions still running then, as many promotion feeds do. Nothing is written to landing or bronze.

# COMMAND ----------

spark.sql(f"""
    CREATE OR REPLACE TEMP VIEW promotions_all_snapshots AS
    SELECT promo_id, sku, promo_type, CAST(discount_pct AS DECIMAL(4,2)) AS discount_pct,
           CAST(start_date AS DATE) AS start_date, CAST(end_date AS DATE) AS end_date, snapshot_date
    FROM {BRONZE}.ref_promotions
    UNION ALL
    SELECT promo_id, sku, promo_type, CAST(discount_pct AS DECIMAL(4,2)),
           CAST(start_date AS DATE), CAST(end_date AS DATE), DATE'2026-10-01'
    FROM {BRONZE}.ref_promotions
    WHERE snapshot_date = (SELECT MIN(snapshot_date) FROM {BRONZE}.ref_promotions)
      AND CAST(end_date AS DATE) >= DATE'2026-10-01'""")

# Season 2 today: the latest file only, used for every day
promo_day(spark.sql("""
    SELECT * EXCEPT (snapshot_date) FROM promotions_all_snapshots
    WHERE snapshot_date = (SELECT MAX(snapshot_date) FROM promotions_all_snapshots)""")
).createOrReplaceTempView("promo_day_latest")

# The fix: each day uses the newest snapshot that existed on that day
spark.sql("""
    CREATE OR REPLACE TEMP VIEW promo_day_as_known AS
    WITH windows AS (
        SELECT snapshot_date, LEAD(snapshot_date) OVER (ORDER BY snapshot_date) AS next_snapshot
        FROM (SELECT DISTINCT snapshot_date FROM promotions_all_snapshots)),
    days AS (
        SELECT p.promo_id, p.sku, p.promo_type, p.discount_pct, promo_date
        FROM promotions_all_snapshots p
        JOIN windows w ON w.snapshot_date = p.snapshot_date
        LATERAL VIEW explode(sequence(p.start_date, p.end_date)) d AS promo_date
        WHERE promo_date >= w.snapshot_date AND (w.next_snapshot IS NULL OR promo_date < w.next_snapshot))
    SELECT promo_id, sku, promo_type, discount_pct, promo_date
    FROM (SELECT *, ROW_NUMBER() OVER (PARTITION BY sku, promo_date
                                       ORDER BY discount_pct DESC, promo_id) AS rn FROM days)
    WHERE rn = 1""")

display(spark.sql(f"""
    SELECT 'latest file only' AS rule,
           (SELECT COUNT(DISTINCT promo_id) FROM promotions_all_snapshots WHERE snapshot_date = DATE'2026-10-01') AS promotions_in_file,
           COUNT(*) AS september_promotion_lines, SUM(s.line_total) AS september_promotion_sales
    FROM {SILVER}.sales_lines s
    JOIN promo_day_latest d ON d.sku = s.sku AND d.promo_date = s.trading_date
    WHERE NOT s.is_void AND s.trading_date BETWEEN '2026-09-01' AND '2026-09-30'
    UNION ALL
    SELECT 'as known on the day',
           (SELECT COUNT(DISTINCT promo_id) FROM promotions_all_snapshots),
           COUNT(*), SUM(s.line_total)
    FROM {SILVER}.sales_lines s
    JOIN promo_day_as_known d ON d.sku = s.sku AND d.promo_date = s.trading_date
    WHERE NOT s.is_void AND s.trading_date BETWEEN '2026-09-01' AND '2026-09-30'"""))

# COMMAND ----------

# MAGIC %md
# MAGIC ## 8. Erasure: deleting isn't erasing
# MAGIC Episode 27's erased cards, pinned to the 6 October delivery, and a practice copy of silver up to the same
# MAGIC delivery, with deletion vectors on.

# COMMAND ----------

AS_AT = "2026-10-06"   # episode 27's pin
erased_members = (spark.read.schema("op STRING, member_id BIGINT").json(CRM_CHANGES)
                  .withColumn("delivered", F.regexp_extract("_metadata.file_path", r"delivered=([0-9-]+)", 1))
                  .filter((F.col("op") == "d") & (F.col("delivered") <= AS_AT))
                  .select("member_id").distinct())
(spark.read.option("header", True).csv(CRM_EXPORT)
    .select(F.col("member_id").cast("bigint").alias("member_id"), "card_no")
    .join(erased_members, "member_id")
    .createOrReplaceTempView("erased_cards"))

ERASE_DEMO = f"{CATALOG}.sandbox.erasure_demo"
spark.sql(f"DROP TABLE IF EXISTS {ERASE_DEMO}")      # start clean: a rerun must not inherit the 0-hour retention below
spark.sql(f"""
    CREATE TABLE {ERASE_DEMO}
    TBLPROPERTIES ('delta.enableDeletionVectors' = true,
                   'delta.autoOptimize.autoCompact' = false)     -- so nothing but our own commands rewrites files
    AS SELECT * FROM {SILVER}.sales_lines WHERE delivered <= DATE'{AS_AT}'""")

display(spark.sql(f"UPDATE {ERASE_DEMO} SET card_no = NULL WHERE card_no IN (SELECT card_no FROM erased_cards)"))

display(spark.sql(f"""
    SELECT (SELECT COUNT(*) FROM {ERASE_DEMO} WHERE card_no IN (SELECT card_no FROM erased_cards)) AS now,
           (SELECT COUNT(*) FROM {ERASE_DEMO} VERSION AS OF 0
            WHERE card_no IN (SELECT card_no FROM erased_cards))                                AS version_0"""))

# COMMAND ----------

def erasure_history():
    """What each command did to the files: deletion vectors, files removed from the table, files deleted from storage."""
    return (spark.sql(f"DESCRIBE HISTORY {ERASE_DEMO}")
            .select("version", "operation",
                    F.col("operationMetrics.numDeletionVectorsAdded").alias("deletion_vectors_added"),
                    F.col("operationMetrics.numRemovedFiles").alias("files_removed_from_table"),
                    F.col("operationMetrics.numDeletedFiles").alias("files_deleted_from_storage"))
            .orderBy("version"))

# Practice table only: let VACUUM delete old files straight away. Never do this on a real table.
# (It also means Databricks now refuses any time travel on this table: time travel can't go past the retention.)
spark.sql(f"ALTER TABLE {ERASE_DEMO} SET TBLPROPERTIES ('delta.deletedFileRetentionDuration' = 'interval 0 hours')")
spark.sql(f"VACUUM {ERASE_DEMO}")
display(erasure_history())

# COMMAND ----------

spark.sql(f"REORG TABLE {ERASE_DEMO} APPLY (PURGE)")
spark.sql(f"VACUUM {ERASE_DEMO}")
display(erasure_history())

# COMMAND ----------

# MAGIC %md
# MAGIC ### Tokens: erase one mapping row instead of rewriting history
# MAGIC At ingestion, each card number is swapped for a **random** token (never a hash of the card). Only
# MAGIC `card_tokens` knows which token is which card; in production it lives in a schema only ingestion can read.

# COMMAND ----------

TOKENS = f"{CATALOG}.sandbox.card_tokens"
LINES_TOKENISED = f"{CATALOG}.sandbox.sales_lines_tokenised"
spark.sql(f"""
    CREATE OR REPLACE TABLE {TOKENS}
    TBLPROPERTIES ('delta.enableDeletionVectors' = true)
    AS SELECT card_no, uuid() AS card_token
    FROM (SELECT DISTINCT card_no FROM {SILVER}.sales_lines
          WHERE card_no IS NOT NULL AND card_no <> '' AND delivered <= DATE'{AS_AT}')""")
spark.sql(f"""
    CREATE OR REPLACE TABLE {LINES_TOKENISED} AS
    SELECT s.* EXCEPT (card_no), t.card_token
    FROM {SILVER}.sales_lines s
    LEFT JOIN {TOKENS} t ON t.card_no = s.card_no
    WHERE s.delivered <= DATE'{AS_AT}'""")
print(spark.table(TOKENS).count(), "cards, each with a random token")

# COMMAND ----------

# Erasure: one delete on the mapping table
display(spark.sql(f"DELETE FROM {TOKENS} WHERE card_no IN (SELECT card_no FROM erased_cards)"))

display(spark.sql(f"""
    WITH orphaned AS (
        SELECT l.* FROM {LINES_TOKENISED} l
        LEFT ANTI JOIN {TOKENS} t ON t.card_token = l.card_token
        WHERE l.card_token IS NOT NULL)
    SELECT (SELECT COUNT(*) FROM {LINES_TOKENISED})                                    AS lines,
           (SELECT SUM(CASE WHEN NOT is_void THEN line_total END) FROM {LINES_TOKENISED}) AS net_sales,
           (SELECT COUNT(*) FROM orphaned)                                             AS lines_on_an_orphaned_token,
           (SELECT COUNT(DISTINCT txn_id) FROM orphaned)                               AS baskets,
           (SELECT COUNT(DISTINCT card_token) FROM orphaned)                           AS tokens"""))

# COMMAND ----------

# The mapping table has history too: purge and vacuum it (practice table, so retention 0 again)
spark.sql(f"ALTER TABLE {TOKENS} SET TBLPROPERTIES ('delta.deletedFileRetentionDuration' = 'interval 0 hours')")
spark.sql(f"REORG TABLE {TOKENS} APPLY (PURGE)")
spark.sql(f"VACUUM {TOKENS}")
print("card_tokens purged and vacuumed")

# COMMAND ----------

# MAGIC %md
# MAGIC ## 9. Schema drift without Auto Loader
# MAGIC Two deliveries of till files: 4 October (the old header) and 5 October, after episode 18's till upgrade put
# MAGIC `checkout_type` in the middle. Landing is only read; everything is written to `sandbox`.

# COMMAND ----------

DRIFT_DELIVERIES = ["2026-10-04", "2026-10-05"]
BATCH_FILES = sorted(f.path for d in DRIFT_DELIVERIES for f in dbutils.fs.ls(f"{POS}/delivered={d}"))
OLD_COLUMNS = ["txn_id", "store_id", "till_id", "txn_ts", "txn_type", "loyalty_card_no", "sku", "qty",
               "unit_price", "discount_amt", "line_total", "payment_type", "is_void", "promo_code"]
print(len(BATCH_FILES), "files")

# The naive batch read: header on, and the columns the job knew before the upgrade, as strings
naive = (spark.read.option("header", True)
         .schema(", ".join(f"{c} STRING" for c in OLD_COLUMNS))
         .csv(BATCH_FILES))
display(naive.groupBy(F.col("txn_ts").isin("STAFFED", "SELF").alias("txn_ts_holds_a_checkout_type")).count())

# COMMAND ----------

display(naive.filter("txn_ts IN ('STAFFED', 'SELF')").limit(3))

# COMMAND ----------

REQUIRED = OLD_COLUMNS[:-1]          # promo_code only arrived on 22 September, so older files may not have it
EVOLVE = f"{CATALOG}.sandbox.pos_batch_evolve"
RESCUE = f"{CATALOG}.sandbox.pos_batch_rescue"
LOADED = f"{CATALOG}.sandbox.pos_batch_loaded_files"


def read_csv_by_header(paths, required):
    """Read CSV files by their own header names: group files by header line, read each group, union by name."""
    groups = {}
    for path in paths:
        header = dbutils.fs.head(path, 4096).splitlines()[0].strip()      # Fabric/Synapse: notebookutils.fs.head
        missing = set(required) - set(header.split(","))
        if missing:
            raise ValueError(f"{path} has no {sorted(missing)}. A renamed or dropped column needs a person, not a guess.")
        groups.setdefault(header, []).append(path)
    parts = [(spark.read.option("header", True)
                  .schema(", ".join(f"`{c}` STRING" for c in header.split(",")))
                  .csv(files)
                  .withColumn("_source_file", F.col("_metadata.file_path"))
                  .withColumn("delivered", F.regexp_extract("_source_file", r"delivered=([0-9-]+)", 1))
                  .withColumn("_ingested_at", F.current_timestamp()))
             for header, files in groups.items()]
    for header, files in groups.items():
        print(f"  {len(files)} file(s) with header: {header}")
    return reduce(lambda a, b: a.unionByName(b, allowMissingColumns=True), parts)


def rescue_unknown(rows, known):
    """Keep the table's columns; pack any column it doesn't know into _rescued_data, as JSON."""
    extra = [c for c in rows.columns if c not in known]
    rescued = F.lit(None).cast("string")
    if extra:                                    # only when one of them has a value: older files give NULL, not {}
        rescued = F.when(F.coalesce(*[F.col(c) for c in extra]).isNotNull(), F.to_json(F.struct(*extra)))
    rows = rows.withColumn("_rescued_data", rescued).drop(*extra)
    return rows.select(*[F.col(c) if c in rows.columns else F.lit(None).cast("string").alias(c) for c in known])


def load_batch(delivery, mode):
    """One morning, in plain batch: skip files already loaded, read by header, write, then record the files."""
    target = EVOLVE if mode == "evolve" else RESCUE
    listed = [f.path for f in dbutils.fs.ls(f"{POS}/delivered={delivery}")]
    done = set()
    if spark.catalog.tableExists(LOADED):
        done = {r.file_path for r in spark.table(LOADED).filter(F.col("target") == target).collect()}
    new = [p for p in listed if p not in done]
    if not new:
        return (delivery, mode, 0, 0)
    rows = read_csv_by_header(new, REQUIRED)
    exists = spark.catalog.tableExists(target)
    if mode == "rescue":
        known = spark.table(target).columns if exists else [*rows.columns, "_rescued_data"]
        rows = rescue_unknown(rows, known)
    if exists:                                   # rows from a half-finished earlier run of these files: remove them
        sources = ", ".join(f"'{r[0]}'" for r in rows.select("_source_file").distinct().collect())
        spark.sql(f"DELETE FROM {target} WHERE _source_file IN ({sources})")
    writer = rows.write.mode("append")
    if mode == "evolve":
        writer = writer.option("mergeSchema", "true")   # the table gains any new column
    writer.saveAsTable(target)
    (spark.createDataFrame([(p, target) for p in new], "file_path STRING, target STRING")
        .withColumn("loaded_at", F.current_timestamp())
        .write.mode("append").saveAsTable(LOADED))
    return (delivery, mode, len(new), spark.table(target).filter(F.col("delivered") == delivery).count())


for table in [EVOLVE, RESCUE, LOADED]:
    spark.sql(f"DROP TABLE IF EXISTS {table}")
log = [load_batch(d, mode) for mode in ["evolve", "rescue"] for d in [*DRIFT_DELIVERIES, DRIFT_DELIVERIES[-1]]]
display(spark.createDataFrame(log, "delivery STRING, mode STRING, files_loaded INT, rows_for_that_delivery BIGINT"))

# COMMAND ----------

display(spark.sql(f"""
    SELECT 'evolve' AS mode, delivered, CAST(checkout_type AS STRING) AS new_column, COUNT(*) AS rows_
    FROM {EVOLVE} GROUP BY ALL
    UNION ALL
    SELECT 'rescue', delivered, _rescued_data, COUNT(*) FROM {RESCUE} GROUP BY ALL
    ORDER BY mode, delivered, new_column"""))

# COMMAND ----------

# The proof: the batch table equals Auto Loader's bronze for the same two deliveries, column by column
COLS = "txn_id, store_id, till_id, checkout_type, txn_ts, txn_type, loyalty_card_no, sku, qty, unit_price, " \
       "discount_amt, line_total, payment_type, is_void, promo_code"
in_list = ", ".join(f"'{d}'" for d in DRIFT_DELIVERIES)
display(spark.sql(f"""
    WITH batch AS (SELECT {COLS} FROM {EVOLVE}),
         auto_loader AS (SELECT {COLS} FROM {BRONZE}.pos_transactions WHERE CAST(delivered AS STRING) IN ({in_list}))
    SELECT (SELECT COUNT(*) FROM batch) AS batch_rows,
           (SELECT COUNT(*) FROM auto_loader) AS auto_loader_rows,
           (SELECT COUNT(*) FROM (SELECT * FROM batch EXCEPT ALL SELECT * FROM auto_loader)) AS only_batch,
           (SELECT COUNT(*) FROM (SELECT * FROM auto_loader EXCEPT ALL SELECT * FROM batch)) AS only_auto_loader"""))

# COMMAND ----------

# MAGIC %md
# MAGIC ## Homework
# MAGIC Using `gold.fact_web_order_line`: which store fulfilled the most online value in September (orders that
# MAGIC weren't cancelled), and how much of that value was click and collect?
# MAGIC
# MAGIC Put your answer in the comments. The answer is pinned under the video, and in `homework_answer.sql`.

# COMMAND ----------

# MAGIC %md ## Clean up every practice table (after the homework)

# COMMAND ----------

for table in [FACT, DIM_STORE, PRODUCTS_DEMO, ERASE_DEMO, TOKENS, LINES_TOKENISED, EVOLVE, RESCUE, LOADED]:
    spark.sql(f"DROP TABLE IF EXISTS {table}")
print("sandbox practice tables dropped")
