-- Kestrel declarative pipeline: the tills, bronze to gold (episode 29)
-- If you used the fallback catalog in episode 02, change /Volumes/kestrel/ to /Volumes/workspace/.

-- Bronze: every till file, once, as strings, by header name. A log: a streaming table.
CREATE OR REFRESH STREAMING TABLE bronze_pos_transactions
COMMENT 'Every till line as received: all strings, plus its file and load time. Never cleaned.'
AS SELECT
  *,
  _metadata.file_path  AS _source_file,
  current_timestamp()  AS _ingested_at
FROM STREAM read_files(
  '/Volumes/kestrel/landing/pos/transactions',
  format => 'csv',
  header => true,
  inferColumnTypes => false);

-- Silver: one row per real till line (episode 19's rules). A function of all of bronze: a materialized view.
-- One delivery per logical file: a re-sent copy is dropped however late it arrives. Identical lines are kept.
CREATE OR REFRESH MATERIALIZED VIEW silver_sales_lines
TBLPROPERTIES ('delta.feature.timestampNtz' = 'supported')   -- TIMESTAMP_NTZ columns need this table feature in a pipeline
COMMENT 'One row per real till line, typed and conformed from bronze_pos_transactions. One delivery per logical file.'
AS
WITH typed AS (
  SELECT
    txn_id, store_id,
    CAST(till_id AS INT)                                   AS till_id,
    checkout_type,
    to_date(txn_ts, 'dd/MM/yyyy HH:mm:ss')                  AS trading_date,
    to_timestamp_ntz(txn_ts, 'dd/MM/yyyy HH:mm:ss')         AS txn_ts_local,
    txn_type,
    regexp_replace(loyalty_card_no, ' ', '')                AS card_no,
    sku,
    CAST(qty AS INT)                                       AS qty,
    CAST(unit_price AS DECIMAL(10,2))                      AS unit_price,
    CAST(discount_amt AS DECIMAL(10,2))                    AS discount_amt,
    CAST(line_total AS DECIMAL(10,2))                      AS line_total,
    payment_type,
    is_void = 'Y'                                          AS is_void,
    promo_code,
    CAST(delivered AS DATE)                                AS delivered,
    _source_file,
    regexp_replace(element_at(split(_source_file, '/'), -1), '_resend', '') AS _logical_file,
    _ingested_at
  FROM bronze_pos_transactions
  WHERE txn_id <> 'txn_id'                                 -- the stray header row (episode 07)
)
SELECT * EXCEPT (first_delivery)
FROM (SELECT *, MIN(delivered) OVER (PARTITION BY _logical_file) AS first_delivery FROM typed)
WHERE delivered = first_delivery;

-- Gold: net sales per store per trading day. Reads the pipeline's own tables, by their short names.
CREATE OR REFRESH MATERIALIZED VIEW gold_daily_store_sales
COMMENT 'One row per store per trading day: baskets and net sales (sales and returns, voids excluded).'
AS SELECT
  s.trading_date, s.store_id, st.store_name, st.format,
  COUNT(DISTINCT s.txn_id) AS baskets,
  SUM(s.line_total)        AS net_sales
FROM silver_sales_lines s
LEFT JOIN silver_stores st ON st.store_id = s.store_id
WHERE NOT s.is_void
GROUP BY s.trading_date, s.store_id, st.store_name, st.format;
