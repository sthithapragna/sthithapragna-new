-- Kestrel declarative pipeline: the store list (episode 28)
-- If you used the fallback catalog in episode 02, change /Volumes/kestrel/ to /Volumes/workspace/.

-- Bronze: every store snapshot file, exactly as received. A log, so a streaming table.
CREATE OR REFRESH STREAMING TABLE bronze_ref_stores
COMMENT 'Every store snapshot file as received: all strings, plus its file and snapshot date.'
AS SELECT
  *,
  _metadata.file_path AS _source_file,
  to_date(regexp_extract(_metadata.file_name, '([0-9]{4}-[0-9]{2}-[0-9]{2})', 1)) AS snapshot_date
FROM STREAM read_files(
  '/Volumes/kestrel/landing/reference/stores',
  format => 'csv',
  header => true,
  inferColumnTypes => false);

-- Silver: the current store list. A state, so a materialized view.
CREATE OR REFRESH MATERIALIZED VIEW silver_stores
COMMENT 'One row per store, from the latest snapshot.'
AS SELECT
  store_id, store_name, format, region_code, region_name, town, postcode,
  CAST(open_date AS DATE) AS open_date,
  CAST(sqft AS INT)       AS sqft,
  is_24h = 'Y'            AS is_24h,
  snapshot_date
FROM bronze_ref_stores
WHERE snapshot_date = (SELECT MAX(snapshot_date) FROM bronze_ref_stores);

-- Gold: stores by format.
CREATE OR REFRESH MATERIALIZED VIEW gold_stores_by_format
COMMENT 'Number of stores in each format, from the current store list.'
AS SELECT format, COUNT(*) AS stores
FROM silver_stores
GROUP BY format;
