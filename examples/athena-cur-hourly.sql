-- Hourly unblended cost per account and service from an AWS Cost and Usage Report (CUR 2.0 / Data Exports)
-- queried with Amazon Athena. Replace the table name with your own.
-- Save the result as CSV and run:  costwatch scan aws.csv --budget 500
SELECT
  date_format(date_trunc('hour', line_item_usage_start_date), '%Y-%m-%dT%H:00:00Z') AS line_item_usage_start_date,
  line_item_usage_account_id,
  line_item_product_code,
  SUM(line_item_unblended_cost) AS line_item_unblended_cost,
  line_item_currency_code
FROM my_cur_database.my_cur_table
WHERE line_item_usage_start_date >= date_add('day', -35, current_date)
GROUP BY 1, 2, 3, 5
ORDER BY 1;
