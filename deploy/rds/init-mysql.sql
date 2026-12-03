-- Create the QNB app database and user on an AWS RDS MySQL (8.0.19+) or Aurora MySQL (3.x) instance.
--
-- Used when QNB_PERSISTENCE=mysql. Only the app database moves to MySQL; the categorical databases
-- (qnb_catalog) stay on PostgreSQL (deploy/rds/init.sql).
--
-- Run once as the RDS master user (from the project root):
--
--   docker run --rm -it -v "$PWD/deploy/rds:/rds:ro" mysql:8.4 sh -c '
--     mysql --host=<rds-endpoint>.rds.amazonaws.com --port=3306 --user=<master-user> -p \
--       --ssl-mode=VERIFY_IDENTITY --ssl-ca=/rds/global-bundle.pem \
--       --init-command="SET @qnb_password = '"'"'<app password>'"'"'" < /rds/init-mysql.sql'
--
-- Then set in .env (URL-encode special characters of the password):
--
--   QNB_PERSISTENCE=mysql
--   QNB_CLOUD_MYSQL_URL=mysql://qnb:<password>@<rds-endpoint>.rds.amazonaws.com:3306/qnb?ssl_ca=/etc/ssl/rds/global-bundle.pem
--
-- Safe to re-run: the user gets the given password again, an existing database is kept.

-- utf8mb4_bin: every Unicode character (emoji included) and exact, case-sensitive comparison, as in SQLite
CREATE DATABASE IF NOT EXISTS qnb CHARACTER SET utf8mb4 COLLATE utf8mb4_bin;

-- CREATE USER / ALTER USER do not take variables: build the statements with the password quoted.
SET @quoted = QUOTE(@qnb_password);
SET @create = CONCAT('CREATE USER IF NOT EXISTS ''qnb''@''%'' IDENTIFIED BY ', @quoted, ' REQUIRE SSL');
PREPARE stmt FROM @create; EXECUTE stmt; DEALLOCATE PREPARE stmt;
SET @alter = CONCAT('ALTER USER ''qnb''@''%'' IDENTIFIED BY ', @quoted, ' REQUIRE SSL');
PREPARE stmt FROM @alter; EXECUTE stmt; DEALLOCATE PREPARE stmt;

-- Only its own database: tables are created and extended by the app at start-up (memdb.ensure_mirror).
GRANT SELECT, INSERT, UPDATE, DELETE, CREATE, ALTER, DROP, INDEX ON qnb.* TO 'qnb'@'%';

SELECT 'QNB MySQL database and user are ready.' AS status;
