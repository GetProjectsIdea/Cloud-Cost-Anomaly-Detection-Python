-- Hourly cost per project and service from the Google Cloud Billing export to BigQuery.
-- Replace the table name with your own standard usage cost export table.
-- Save the result as CSV and run:  costwatch scan gcp.csv --budget 500
SELECT
  FORMAT_TIMESTAMP('%Y-%m-%d %H:00:00 UTC', usage_start_time) AS usage_start_time,
  project.id AS project_id,
  service.description AS service_description,
  SUM(cost) AS cost,
  currency,
  SUM(IFNULL((SELECT SUM(c.amount) FROM UNNEST(credits) AS c), 0)) AS credits_amount
FROM `my-billing-project.billing_export.gcp_billing_export_v1_XXXXXX_XXXXXX_XXXXXX`
WHERE usage_start_time >= TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL 35 DAY)
GROUP BY 1, 2, 3, 5
ORDER BY 1;
