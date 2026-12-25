-- Season 2 bonus homework: which store fulfilled the most online value in September
-- (orders that weren't cancelled), and how much of that value was click and collect?
SELECT s.store_id, s.store_name,
       COUNT(DISTINCT w.order_id)                                            AS orders,
       SUM(w.line_value)                                                     AS online_value,
       SUM(CASE WHEN w.delivery_type = 'CLICK_COLLECT' THEN w.line_value END) AS click_and_collect
FROM kestrel.gold.fact_web_order_line w
JOIN kestrel.gold.dim_store s ON s.store_key = w.store_key
JOIN kestrel.gold.dim_date d  ON d.date_key = w.date_key
WHERE d.month_key = 202609 AND w.latest_status <> 'CANCELLED'
GROUP BY s.store_id, s.store_name
ORDER BY online_value DESC
LIMIT 3;

-- 0334  Kestrel Wrexham Superstore 2   648 orders   58,094.98   click and collect 17,117.34
-- 0313  Kestrel Sunderland Dark        653 orders   56,665.51
-- 0171  Kestrel Liverpool Superstore   651 orders   56,647.36
--
-- The answer: Wrexham Superstore 2, 58,094.98 of online value, 17,117.34 of it click and collect.
-- Tempting wrong: Sunderland Dark, which fulfilled the most orders (653), but not the most value.
