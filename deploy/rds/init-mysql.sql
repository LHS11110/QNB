-- Create the QNB databases and users on an AWS RDS MySQL (8.0.19+) or Aurora MySQL (3.x) instance.
--
-- Used when QNB_PERSISTENCE=mysql:
--   qnb          app database (the in-memory store's write-behind mirror); user `qnb`
--   qnb_<n>_<db> categorical databases, one per account and declared database; user `qnb_catalog`
--                creates them, so it gets privileges on every database matching `qnb\_%` (which
--                does not match `qnb` itself: the two users cannot touch each other's data)
--
-- Run once as the RDS master user (from the project root), with the two passwords in variables:
--
--   docker run --rm -i -v "$PWD/deploy/rds:/rds:ro" mysql:8.4 mysql \
--     --host=<rds-endpoint>.rds.amazonaws.com --port=3306 --user=<master-user> -p \
--     --ssl-mode=VERIFY_IDENTITY --ssl-ca=/rds/global-bundle.pem \
--     --init-command="SET @qnb_password = '<app password>', @catalog_password = '<catalog password>'" \
--     < deploy/rds/init-mysql.sql
--
-- Then set in .env (URL-encode special characters of the passwords):
--
--   QNB_PERSISTENCE=mysql
--   QNB_CLOUD_MYSQL_URL=mysql://qnb:<app password>@<rds-endpoint>:3306/qnb?ssl_ca=/etc/ssl/rds/global-bundle.pem
--   QNB_CLOUD_CATDB_URL=mysql://qnb_catalog:<catalog password>@<rds-endpoint>:3306/?ssl_ca=/etc/ssl/rds/global-bundle.pem
--
-- Safe to re-run: the users get the given passwords again, existing databases are kept.

-- utf8mb4_bin: every Unicode character (emoji included) and exact, case-sensitive comparison, as in SQLite
CREATE DATABASE IF NOT EXISTS qnb CHARACTER SET utf8mb4 COLLATE utf8mb4_bin;

-- CREATE USER / ALTER USER do not take variables: build the statements with the passwords quoted.
-- A missing variable quotes as NULL, which fails the statement instead of creating a user without one.
SET @create = CONCAT('CREATE USER IF NOT EXISTS ''qnb''@''%'' IDENTIFIED BY ', QUOTE(@qnb_password), ' REQUIRE SSL');
PREPARE stmt FROM @create; EXECUTE stmt; DEALLOCATE PREPARE stmt;
SET @alter = CONCAT('ALTER USER ''qnb''@''%'' IDENTIFIED BY ', QUOTE(@qnb_password), ' REQUIRE SSL');
PREPARE stmt FROM @alter; EXECUTE stmt; DEALLOCATE PREPARE stmt;

SET @create = CONCAT('CREATE USER IF NOT EXISTS ''qnb_catalog''@''%'' IDENTIFIED BY ', QUOTE(@catalog_password), ' REQUIRE SSL');
PREPARE stmt FROM @create; EXECUTE stmt; DEALLOCATE PREPARE stmt;
SET @alter = CONCAT('ALTER USER ''qnb_catalog''@''%'' IDENTIFIED BY ', QUOTE(@catalog_password), ' REQUIRE SSL');
PREPARE stmt FROM @alter; EXECUTE stmt; DEALLOCATE PREPARE stmt;

-- App user: only its own database. Tables are created and extended by the app at start-up.
GRANT SELECT, INSERT, UPDATE, DELETE, CREATE, ALTER, DROP, INDEX ON qnb.* TO 'qnb'@'%';

-- Categorical user: the per-account databases it creates (tables, foreign keys, the $violations views).
GRANT SELECT, INSERT, UPDATE, DELETE, CREATE, ALTER, DROP, INDEX, REFERENCES, CREATE VIEW, SHOW VIEW
  ON `qnb\_%`.* TO 'qnb_catalog'@'%';

SELECT user, host, ssl_type FROM mysql.user WHERE user IN ('qnb', 'qnb_catalog');
SHOW GRANTS FOR 'qnb'@'%';
SHOW GRANTS FOR 'qnb_catalog'@'%';
