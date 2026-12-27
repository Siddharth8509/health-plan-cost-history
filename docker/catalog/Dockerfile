# Iceberg REST catalog that keeps its data in Postgres instead of a throwaway SQLite file.
FROM apache/iceberg-rest-fixture:1.10.1
USER root
ADD --chmod=644 --checksum=sha256:31fbf6f06b2217fb51d5100cee51b22625cc81640da0679b47914e54c1e6377c https://repo1.maven.org/maven2/org/postgresql/postgresql/42.7.12/postgresql-42.7.12.jar /usr/lib/iceberg-rest/postgresql.jar
USER iceberg
CMD ["java", "-Xmx320m", "-cp", "iceberg-rest-adapter.jar:postgresql.jar", "org.apache.iceberg.rest.RESTCatalogServer"]
