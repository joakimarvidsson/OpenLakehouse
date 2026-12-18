# Existing full-stack OSS lakehouse projects

Researched 2026-10-11. The question: is there an existing open-source "lakehouse platform in a box" we could adopt wholesale instead of building OpenLakehouse?

**Short answer: no.** None of the candidates combines all of the following:
- (a) a permissive license end-to-end
- (b) Iceberg REST and Polaris as the catalog
- (c) a single-node Compose deployment
- (d) a unified control-plane UI
- (e) active maintenance

Several are useful as **reference Compose files** or as sources of integration code.

A name check: a web search for "OpenLakehouse" as a GitHub project found no project with that name. ([search](https://github.com/topics/lakehouse); "lakehouse" topic only.) A trademark check was **not** done.

| Project | What it is | License | Activity (evidence) | Fit for wholesale adoption | Take from it |
|---|---|---|---|---|---|
| **Ilum** ([ilum.cloud](https://ilum.cloud), [llms.txt](https://ilum.cloud/llms.txt)) | "Free data lakehouse platform" on Kubernetes: Spark, Jupyter, Airflow, MLflow, plus a Hadoop/Cloudera migration toolkit ("Bifrost") | **Proprietary / freemium** (AlternativeTo lists "Freemium, Proprietary"). No public source repo found; `ilum-cloud/doc` has 7 stars and is docs only. | Commercial product | **No.** Not open source, K8s-first, Spark-centric. | UX ideas: a module catalog and Spark job UI |
| **Stackable Data Platform** ([demo](https://docs.stackable.tech/home/24.7/demos/data-lakehouse-iceberg-trino-spark/)) | K8s operators for Trino, Spark, Kafka, Druid, Superset, NiFi, OPA, plus demos | Operators are **OSL-3.0** (copyleft; R `stackabletech/trino-operator/main/LICENSE`). `demos` is Apache-2.0. | `trino-operator` pushed 2026-10-01, 63 stars (E) | **No.** K8s-only (the Iceberg demo needs about 12 nodes), OSL-3.0 is copyleft, no Polaris, no unified UI. | Reference for the later K8s phase and OPA patterns |
| **Polaris guides** (`apache/polaris` → `site/content/guides/{keycloak,rustfs,trino,spark,jdbc,telemetry,ozone}/docker-compose.yml`, all HTTP 200 via raw.githubusercontent.com on 2026-10-11; [k3d+Ozone+Trino blog, 2026-04-04](https://polaris.apache.org/blog/)) | Official Compose examples: Polaris with Keycloak, **RustFS**, Trino, Spark, JDBC/Postgres and telemetry | Apache-2.0 | `main` branch, maintained with Polaris 1.8.0. (The RustFS guide still pins `rustfs/rustfs:1.0.0-beta.8`.) | **No** (examples, not a platform). But they are the **best seed** for our Compose files. | Bootstrap scripts (catalog, principal and role setup), Keycloak realm JSON |
| Dremio / Alex Merced tutorials ([datalakehousehub](https://datalakehousehub.com/blog/2025-10-intro-to-apache-iceberg-with-apache-polaris-and-apache-spark/)) | Compose: Polaris + Spark/Jupyter + MinIO | Varies (blog code) | 2025 posts. MinIO-based, so now stale. | No | Learning material |
| Community repos (e.g., `Jsarde/iceberg-lakehouse`: Trino + MinIO + Nessie; `mankala29/polaris-with-minio`) | Hobby Compose stacks | No license or unknown | `Jsarde/iceberg-lakehouse`: 0 stars, last push 2024-12-28 (E). The other repo is missing from E. | No | – |
| Dagster + dbt + Iceberg + Nessie samples ([dev.to](https://dev.to/ridameftah/building-a-modern-data-platform-dagster-dbt-iceberg-5b25)) | Local learning stack | Unknown | Blog | No | Dagster asset layout ideas |
| **Open Data Hub** (`opendatahub-io/opendatahub-operator`) | Red Hat's upstream AI/ML platform (Jupyter, KServe, Ray, pipelines) | Apache-2.0 | Pushed 2026-10-06, 109 stars (E) | **No.** OpenShift/K8s-centric and ML-focused, with no lakehouse catalog. | ML-serving patterns for later |
| **Kubeflow** | ML platform on K8s | Apache-2.0 | 15,897 stars, pushed 2026-09-30 (E) | No (K8s, ML only) | – |
| **Apache Amoro** | Lakehouse *management* (Iceberg/Paimon optimisation and compaction service with a UI) | Apache-2.0 | 1,187 stars; last release v0.8.1-incubating 2025-09-11 (E) | No, but it is a **candidate component** for table maintenance | Compaction and snapshot expiry service, evaluate later |
| **Nimtable** | Web UI and maintenance for Iceberg catalogs | Apache-2.0 | 456 stars, last push 2026-01-12 (E). Activity is slowing. | No | UI inspiration for the catalog browser |
| **OLake** (`datazip-inc/olake`) | DB → Iceberg replication (CDC) | Apache-2.0 | 1,471 stars, pushed 2026-10-06 (E) | No (ingestion only) | Possible lighter alternative to Debezium + Kafka for DB→Iceberg. Evaluate later. |
| **Sail** (`lakehq/sail`) | Spark-Connect-compatible engine in Rust | Apache-2.0 | 3,422 stars, pushed 2026-10-09 (E) | No (engine only) | Watch as a lightweight Spark substitute |

## Conclusion

- **Build OpenLakehouse** as a thin, permissively licensed integration layer: Compose profiles, a FastAPI control plane and a React UI over upstream images.
- **Seed** it from the Apache Polaris getting-started Compose files and the Keycloak example (both Apache-2.0).
- Re-evaluate Amoro and OLake as optional add-ons after the MVP.
- The differentiator versus everything above: a **single-node "Lite" profile**, Polaris/Iceberg REST as the governed source of truth, a unified UI, and **no K8s requirement** for the first deployment.
