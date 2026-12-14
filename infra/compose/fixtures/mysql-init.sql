-- Synthetic MySQL source for the e2e connector suite (tests/e2e/test_21_mysql.py). Test fixture only.
CREATE TABLE olh_demo.orders (
  id INT PRIMARY KEY,
  customer VARCHAR(32) NOT NULL,
  amount DECIMAL(10, 2) NOT NULL,
  status VARCHAR(16) NOT NULL,
  is_gift TINYINT(1) NOT NULL,
  ordered_on DATE NOT NULL,
  updated_at DATETIME(6) NOT NULL
);
INSERT INTO olh_demo.orders
WITH RECURSIVE seq (i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM seq WHERE i < 300)
SELECT i, CONCAT('cust-', i % 37), ROUND((i * 7 % 1000) / 10.0 + 1, 2), ELT(1 + i % 3, 'new', 'paid', 'shipped'),
       i % 5 = 0, DATE_ADD('2024-01-01', INTERVAL i % 60 DAY),
       TIMESTAMPADD(MINUTE, i, '2024-01-01 00:00:00')
FROM seq;
-- The platform reads with a SELECT-only account.
CREATE USER 'olh_reader'@'%' IDENTIFIED BY 'olh-e2e-mysql-reader-not-for-production';
GRANT SELECT ON olh_demo.orders TO 'olh_reader'@'%';
