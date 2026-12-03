# Sourced once by the mysql image's entrypoint when the local `mysql` Compose service initializes its
# data directory (/docker-entrypoint-initdb.d; not executable, so docker_process_sql — root over the
# socket — is available). The image already created database `qnb` and user `qnb` (MYSQL_DATABASE /
# MYSQL_USER); this adds the categorical-database user, which creates one database per account and
# declared database, named qnb_<account>_<name>.
docker_process_sql <<SQL
CREATE USER IF NOT EXISTS 'qnb_catalog'@'%' IDENTIFIED BY '${QNB_LOCAL_CATALOG_PASSWORD}';
GRANT SELECT, INSERT, UPDATE, DELETE, CREATE, ALTER, DROP, INDEX, REFERENCES, CREATE VIEW, SHOW VIEW
  ON \`qnb\\_%\`.* TO 'qnb_catalog'@'%';
SQL
