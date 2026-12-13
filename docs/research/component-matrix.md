# OpenLakehouse component selection matrix

Evidence gathered on **2026-10-11**. Every fact is linked to the API or page it came from. If a fact could not be checked, it is marked **unverified**.

## How the evidence was gathered (read this first)

| Source | URL pattern | Used for |
|---|---|---|
| GitHub REST API | `api.github.com/repos/<o>/<r>` | **Blocked in this sandbox.** It returned HTTP 403 ("GitHub access to this repository is not enabled for this session"), so it was not used. |
| ecosyste.ms GitHub mirror (abbrev. **E**) | `https://repos.ecosyste.ms/api/v1/hosts/GitHub/repositories/<o>%2F<r>` (+`/releases`, `/tags`) | Stars, SPDX license, `pushed_at`, release and tag dates. The mirror synced between 2026-10-05 and 2026-10-09, so its release lists can lag behind; PyPI, Maven and Docker Hub were used to cross-check. |
| deps.dev (**DD**) | `https://api.deps.dev/v3/projects/github.com%2F<o>%2F<r>` | Repos that are missing from E (dbt-core, GX) |
| PyPI JSON (**P**) | `https://pypi.org/pypi/<pkg>/json` | Python package versions, upload dates and license fields |
| Maven Central (**M**) | `https://repo1.maven.org/maven2/<group>/<artifact>/maven-metadata.xml` | JVM versions (Iceberg, Spark, Trino, Keycloak, Polaris modules) |
| Docker Hub (**D**) | `https://hub.docker.com/v2/repositories/<ns>/<repo>/tags?page_size=8&ordering=last_updated` | Image tags and their dates |
| Raw LICENSE/README (**R**) | `https://raw.githubusercontent.com/<o>/<r>/<branch>/<file>` | License text when SPDX said "other" or was missing |

Facts given to us as already verified in this environment: `apache/polaris:1.8.0` (2026-09-28, Apache-2.0), `rustfs/rustfs:1.0.1` (Apache-2.0, built 2026-10-03), `postgres:17.11`, pyiceberg 0.12.0, duckdb 1.5.6, fastapi 0.143.0, react 19.3.0, vite 8.3.4. All of the ones we re-checked match: D for Polaris and RustFS, P for pyiceberg, duckdb and fastapi.

Key: **Ops** = operational complexity (L/M/H). **Foot** = rough resource footprint for a single-node Compose deployment. The footprints are engineering estimates, not measurements. **Verdict**: `adopt` / `adopt-optional` / `defer` / `reject`.

---

## 1. Table format and libraries

| Component | Latest stable (date) | License | Last push | Stars | Spec / compat notes | Ops | Verdict | Sources |
|---|---|---|---|---|---|---|---|---|
| Apache Iceberg (Java) | **1.12.0** (M, ~2026-09-25 to 30). The E release list still shows 1.11.0 (2026-05-20). | Apache-2.0 | 2026-10-04 | 9,298 | v1/v2 GA, v3 in the Java reference implementation. The 1.12.0 runtime jars are for Spark **3.5, 4.0, 4.1** and Flink up to **2.3**. There is **no Spark 4.2 runtime yet**. | – | **adopt** | E, M `org/apache/iceberg/iceberg-core`, M `iceberg-spark-runtime-4.1_2.13` |
| pyiceberg | **0.12.0** (2026-09-01) | Apache-2.0 | 2026-10-09 | 1,154 | REST catalog client with read, append, overwrite and upsert. Its v3 write coverage is **unverified**. | L | **adopt** (control plane and Python jobs) | E, P `pyiceberg` |
| iceberg-rust | **0.10.1** (2026-08-01); `pyiceberg-core` 0.10.1 | Apache-2.0 | 2026-10-07 | 1,421 | Backs pyiceberg-core and the Rust engines. Less complete than Java. | – | adopt-optional (transitive) | E, P `pyiceberg-core` |
| Delta Lake | delta-spark **4.4.1** (P, 2026-10-05); delta-rs `deltalake` 1.6.6 (2026-09-24) | Apache-2.0 | 2026-10-08 | 9,040 | Mature, but the Databricks-centric ecosystem fits poorly with an Iceberg REST catalog. | – | **reject** as primary format (see ADR-0002). UniForm and read paths are out of scope. | E, P |
| DuckLake | n/a | MIT | 2026-10-11 | 3,291 | A different catalog model (SQL DB as the catalog). DuckDB can copy Iceberg into DuckLake with `iceberg_to_ducklake`. | L | defer | E `duckdb/ducklake` |

## 2. Catalog

| Component | Latest stable (date) | License | Last push | Stars | Compat notes | Ops | Foot | Verdict | Sources |
|---|---|---|---|---|---|---|---|---|---|
| **Apache Polaris** | **1.8.0** (2026-09-28) | Apache-2.0 | 2026-10-09 | 2,085 | Full Iceberg REST spec. Graduated to an Apache TLP (Feb 2026). Supports external OIDC (Keycloak guide), OPA and Ranger authz extensions, JDBC (Postgres) and NoSQL/Mongo persistence, an OpenLineage extension, and a Generic Table API (Delta, Lance). Upstream ships a **RustFS testcontainer** and a **Keycloak testcontainer** (M). 1.8.0 adds `--no-sts`/`--no-kms` to the CLI for S3-compatible stores without STS. | M | ~0.5–1 GB JVM + Postgres | **adopt** | E, D `apache/polaris`, M `org/apache/polaris/` (module list), [blog](https://polaris.apache.org/blog/), [Keycloak guide](https://polaris.apache.org/guides/keycloak/) |
| Lakekeeper | **0.13.6** (2026-09-22) | Apache-2.0 | 2026-10-06 | 1,475 | Rust, single binary plus Postgres. Iceberg REST, OIDC, OpenFGA authz, vended credentials and remote signing. DuckDB documents it as a supported catalog. Pre-1.0. A commercial "Lakekeeper+" edition holds some features (Cedar). | L | ~100–200 MB | adopt-optional (documented fallback and lightweight alternative) | E, D `vakamo/lakekeeper`, [docs](https://docs.lakekeeper.io), [DuckDB catalogs](https://duckdb.org/docs/current/core_extensions/iceberg/catalogs) |
| Apache Gravitino | **1.3.1** (D, 2026-09-30); GH 1.3.0 (2026-06-29) | Apache-2.0 | 2026-10-03 | 3,237 | Metadata federation. Its Iceberg REST server is a separate image (`apache/gravitino-iceberg-rest`). 1.3.0 adds nested namespaces and vended-credential refresh. Wider scope than we need. | H | ~1–2 GB | defer | E, D |
| Unity Catalog OSS | **0.6.0** (2026-08-20) | Apache-2.0 | 2026-10-03 | 3,550 | Delta-first. Spark connectors for 4.0, 4.1 and 4.2. The 0.6.0 release notes centre on Delta and Spark. In OSS, Iceberg REST appears to be read-oriented (UniForm-style), and Iceberg write support through REST in OSS is **unverified**. | M | ~0.5–1 GB | reject for v1 | E, D, release notes via E `/releases` |
| Project Nessie | 0.108.x (E tags, 2026-09) | Apache-2.0 | 2026-10-06 | 1,519 | Git-like catalog with an Iceberg REST endpoint. Momentum has moved to Polaris (some of the same contributors). | M | ~0.5 GB | reject | E |

## 3. Object storage (S3)

| Component | Latest stable (date) | License | Last push | Stars | Notes | Ops | Verdict | Sources |
|---|---|---|---|---|---|---|---|---|
| **RustFS** | **1.0.1** (2026-10-03); 1.0.0 GA 2026-09-16 | Apache-2.0 | 2026-10-04 | 34,371 | Just reached GA. Erasure coding, replication, OIDC and KMS (Vault). Its claims of "2.3× MinIO" performance and 2.7M installs are **self-reported or unverified**. Upstream Polaris tests against it (M `polaris-rustfs-testcontainer` 1.6.0–1.8.0) and ships an official RustFS Compose guide (`apache/polaris/main/site/content/guides/rustfs/docker-compose.yml`). The guide uses `storageType S3`, `endpointInternal http://rustfs:9000` and `pathStyleAccess true`, and still pins the `1.0.0-beta.8` image. Its STS/AssumeRole behaviour for Polaris credential vending is **unverified**; a spike is needed. | L | **adopt** (default, see ADR-0004) | E, D `rustfs/rustfs`, [linuxiac](https://linuxiac.com/rustfs-1-0-s3-compatible-object-storage-reaches-ga/) |
| SeaweedFS | **4.48** (2026-09-28) | Apache-2.0 | 2026-10-09 | 35,349 | Mature. It has its own Iceberg catalog that DuckDB documents. More moving parts (master, volume, filer, s3). | M | adopt-optional (fallback) | E, D `chrislusf/seaweedfs` |
| Garage | **v2.4.1** (tag 2026-09-08) | **AGPL-3.0** | 2026-10-01 | 4,625 | Lightweight and geo-distributed. Its S3 API subset lacks some features (e.g., no object versioning or locking, **unverified for v2.4**). AGPL. | L | defer (fine as an *unmodified separate* service, but not the default) | E (tags) |
| MinIO | last release `RELEASE.2025-10-15T17-29-55Z` (2025-10-16) | **AGPL-3.0** | 2026-04-24 | 61,342 | The README says "**THIS REPOSITORY IS NO LONGER MAINTAINED**" and points users to the AIStor Free and Enterprise products. The Docker Hub tags API for `minio/minio` returns `object not found`. Community binaries and images are gone, and the console was stripped in 2025. | – | **reject** | E, R `minio/minio/master/README.md`, D, [vonng blog](https://vonng.com/en/db/minio-resurrect/) |

## 4. Query engines

| Component | Latest stable (date) | License | Last push | Stars | Iceberg / Polaris compat | Ops | Foot | Verdict | Sources |
|---|---|---|---|---|---|---|---|---|---|
| **DuckDB** (+ `iceberg` ext) | **1.5.6** (2026-09-28) | MIT | 2026-10-02 (ext repo 2026-10-09) | 41,896 / ext 445 | `ATTACH ... (TYPE ICEBERG)` to a REST catalog. A **Polaris page is in the official docs** (OAuth2 client credentials, `ACCESS_DELEGATION_MODE 'vended_credentials'`). Writes need an attached catalog. Supported writes: CREATE/DROP, INSERT, UPDATE, DELETE, MERGE INTO, ALTER (schema and partition spec), partitioned writes, `format-version` 2 or 3. **Limits:** UPDATE/DELETE write *positional deletes only* (no copy-on-write); `write.target-file-size-bytes` is ignored; storage backends are S3, S3 Tables and GCS only. | L | in-process | **adopt** | E, P, [catalogs](https://duckdb.org/docs/current/core_extensions/iceberg/catalogs), [writing](https://duckdb.org/docs/current/core_extensions/iceberg/writing) |
| **Trino** | **483** (2026-07-18). There has been no newer release for about 12 weeks (M, D). | Apache-2.0 | 2026-10-08 | 13,306 | REST catalog: `iceberg.rest-catalog.security=OAUTH2`, `vended-credentials-enabled`, `nested-namespace-enabled`. Spec v1/v2 are GA. **v3 is experimental: "row-level updates, deletes, and OPTIMIZE are not supported"** on v3. | M | 2–4 GB min (coordinator+worker) | **adopt** (Full profile) | E, M `io/trino/trino-main`, D, [Iceberg connector](https://trino.io/docs/current/connector/iceberg.html), [metastores](https://trino.io/docs/current/object-storage/metastores.html) |
| **Apache Spark** | **4.2.0** (M 2026-07-11; pyspark 2026-07-14); 4.1.3 (2026-07-11) | Apache-2.0 | 2026-10-04 | 44,122 | **Compat gap:** Iceberg 1.12.0 has no `iceberg-spark-runtime-4.2`, so pin **Spark 4.1.3 + iceberg-spark-runtime-4.1_2.13:1.12.0**. Docker Hub `apache/spark` top tags are 4.1.3, 4.0.4 and 3.5.9, with no 4.2.0 image. | H | 4+ GB | **adopt** (Full profile; batch, ML, maintenance) | E (tags), M, P, D |
| Apache Doris | 4.1.4.1 (D 2026-10-06); GH release 4.1.3 | Apache-2.0 | 2026-10-02 | 16,023 | Iceberg REST catalog read/write. Polaris integration post Sep 2025. | H | 4–8 GB (FE+BE) | defer | E, D |
| StarRocks | 4.1.6 (D 2026-10-01); GH 4.1.3 (2026-09-17) | Apache-2.0 | 2026-10-06 | 12,156 | Iceberg REST catalog, Polaris integration post Oct 2025. Fast, but overlaps with Trino. | H | 4–8 GB | defer (candidate as a future "warehouse SQL" engine) | E, D `starrocks/allin1-ubuntu` |
| Apache DataFusion / Sail | n/a | Apache-2.0 | 2026-10 | 9,409 / 3,422 | Sail (lakehq) is a Spark-Connect-compatible engine written in Rust, which makes it an interesting lightweight Spark substitute. | – | defer (watch) | E |

## 5. Orchestration, transformation, ingestion

| Component | Latest stable (date) | License | Last push | Stars | Notes | Ops | Verdict | Sources |
|---|---|---|---|---|---|---|---|---|
| **Dagster** | **1.13.26** (P 2026-10-09) | Apache-2.0 | 2026-10-05 | 16,240 | Asset-centric. Integrations for dbt, SQLMesh, dlt, DuckDB and pyiceberg. Weekly releases. | M | **adopt** | E, P, D |
| Prefect | 3.8.8 (2026-10-06) | Apache-2.0 | 2026-10-05 | 23,967 | Task-centric with a lighter server. Weaker asset lineage. | L-M | reject (overlap) | E, P |
| Apache Airflow | 3.3.2 (2026-09-17) | Apache-2.0 | 2026-10-11 | 47,145 | Industry default. Heavier (scheduler, api-server, dag-processor, triggerer). | H | adopt-optional (compat profile later) / defer | E, P |
| dbt Core | **1.12.5** (P 2026-09-15). dbt Core **v2.0 alpha** (Rust, Fusion-based, Apache-2.0) was announced June 2026. | Apache-2.0 (core). Fusion distribution: mixed proprietary and ELv2 | DD | 13,971 (DD) | Fivetran and dbt Labs merger closed 2026-06-01. The `dbt-fusion` repo is now "ARCHIVE: code & issue tracking in dbt-core". The ELv2 status of the remaining Fusion components is **unverified**. | L | adopt-optional (via dagster-dbt, `dbt-duckdb` 1.11.0, `dbt-trino` 1.10.6) | DD, P, R `dbt-labs/dbt-fusion/main/README.md`, [dbt v2 blog](https://docs.getdbt.com/blog/dbt-core-v2-is-here), [license blog](https://www.getdbt.com/blog/new-code-new-license-understanding-the-new-license-for-the-dbt-fusion-engine) |
| SQLMesh | **0.236.3** (2026-10-06) | Apache-2.0 | 2026-10-06 | 3,306 | Moved to `SQLMesh/sqlmesh`; donated to the **Linux Foundation** (2026-03-25). Has virtual environments and column-level lineage. | L | adopt-optional (alternative to dbt; candidate default, decide later) | E `SQLMesh%2Fsqlmesh`, P, [Fivetran PR](https://www.fivetran.com/press/fivetran-contributes-sqlmesh-to-the-linux-foundation-to-advance-open-data-infrastructure) |
| dlt | **1.31.0** (2026-10-07) | Apache-2.0 | 2026-10-07 | 5,937 | Python ELT with an Iceberg destination through pyiceberg. Fits Dagster. | L | **adopt** (ingestion SDK) | E, P |
| Apache Kafka | 4.3.1 (2026-06-23); 4.2.2 (2026-09-28); 4.4.0 in RC | Apache-2.0 | 2026-10-05 | 33,915 | KRaft-only since 4.0. Single broker is OK for dev. | M-H | adopt-optional (streaming add-on) | E (tags), D |
| Redpanda | v26.2.4 (D 2026-10-06) | **BSL-1.1** (core); enterprise features proprietary | 2026-10-08 | 12,602 | Additional Use Grant forbids offering a "Streaming or Queuing Service". Not OSI open source. | L | **reject** (license) | E, R `redpanda-data/redpanda/dev/licenses/bsl.md` |
| Apache Flink | 2.3.0 (2026-06-22) | Apache-2.0 | 2026-10-06 | 26,385 | Iceberg `flink-runtime-2.3` is available in 1.12.0. | H | defer | E (tags), M |
| Debezium | 3.6.1.Final (2026-08-04) | Apache-2.0 | 2026-10-08 | 13,201 | CDC through Kafka Connect or Debezium Server. | M | defer (streaming add-on) | E (tags) |

## 6. ML / AI

| Component | Latest stable (date) | License | Last push | Stars | Notes | Ops | Verdict | Sources |
|---|---|---|---|---|---|---|---|---|
| **MLflow** | **3.17.0** (P 2026-10-07) | Apache-2.0 | 2026-10-04 | 28,251 | Tracking, registry and GenAI tracing. Artifacts go to S3 (RustFS) and the backend store to Postgres. Recent versions have native OIDC/basic auth (scope **unverified**). No `mlflow/mlflow` Docker Hub repo (images are on ghcr). | M | **adopt** | E, P |
| Feast | 0.66.0 (2026-08-21) | Apache-2.0 | 2026-10-11 | 7,323 | Feature store. Pre-1.0. Iceberg offline store exists through contrib (**unverified** maturity). | M | defer | E, P |
| Ray | 2.59.0 (2026-10-02) | Apache-2.0 | 2026-10-08 | 43,992 | Distributed Python/ML. Heavy. | H | defer | E, P |
| Ollama | **v0.40.3** (2026-10-11) | MIT | 2026-10-11 | 182,714 | Simplest local LLM server, CPU or GPU. | L | **adopt** (optional AI assistant profile) | E, D |
| llama.cpp | b11458 (2026-10-06, rolling builds) | MIT | 2026-10-04 | 130,298 | Engine underneath many runtimes. Has an OpenAI-compatible `llama-server`. | L | adopt-optional (alt runtime) | E (tags) |
| vLLM | 0.31.0 (2026-10-05) | Apache-2.0 | 2026-10-08 | 93,366 | High-throughput serving. Effectively needs a GPU. | M-H | adopt-optional (GPU profile) | E, P |

## 7. Notebooks and BI

| Component | Latest stable (date) | License | Last push | Stars | Notes | Ops | Verdict | Sources |
|---|---|---|---|---|---|---|---|---|
| **Marimo** | **0.25.1** (2026-10-01) | Apache-2.0 | 2026-10-05 | 23,024 | Reactive notebooks stored as Python files (git-friendly). Native DuckDB SQL cells. | L | **adopt** (default notebook) | E, P |
| JupyterLab | 4.6.4 (P 2026-09-21) | BSD-3-Clause | 2026-10-05 | 15,334 | Standard notebook. Spark/PySpark kernels. | L | **adopt** | E, P |
| JupyterHub | 6.0.1 (2026-09-14) | BSD-3-Clause | 2026-10-08 | 8,354 | Multi-user notebooks with a GenericOAuthenticator for Keycloak. Can also spawn marimo. | M | adopt (Full profile) | E (tags), P |
| **Apache Superset** | **6.1.0** (tag 2026-05-01; P 2026-05-13) | Apache-2.0 | 2026-10-10 | 75,101 | Trino and DuckDB dialects. Keycloak OIDC through Flask-AppBuilder (needs some custom config). | M-H | **adopt** | E (tags), P, D |

## 8. Metadata, lineage, quality

| Component | Latest stable (date) | License | Last push | Stars | Notes | Ops | Verdict | Sources |
|---|---|---|---|---|---|---|---|---|
| OpenLineage | spec/clients 1.53.0 (P 2026-09-01) | Apache-2.0 | 2026-10-10 | 2,698 | Standard event model. Emitters for Spark, Airflow, dbt, Flink and Dagster (community), plus a **Polaris extension** (M `polaris-extensions-openlineage` 1.8.0). | L | **adopt** | E, P, M |
| Marquez | 0.51.1 (D 2025-03-27). The E release list stops at 0.50.0 (2024-10). | Apache-2.0 | 2026-09-27 | 2,283 | OpenLineage reference backend. Light (API + Postgres + web). **Release cadence has stalled** (no image in 18 months). | L | adopt-optional (Lite lineage sink) | E, D |
| OpenMetadata | server **2.0.5** (D 2026-10-09); `openmetadata-ingestion` 2.0.5.0 | Root repo **Apache-2.0**, but `ingestion/` is under the **Collate Community License 1.0** (source-available; excludes competing SaaS). PyPI shows that license since at least 1.9.0.0. | 2026-10-05 | 15,376 | Full catalog, glossary, quality and lineage. Needs OpenSearch, MySQL/Postgres and an Airflow-based ingestion runner. | H | adopt-optional (Full profile; license caveat, see ADR-0012) | E, D, P, R `open-metadata/OpenMetadata/main/ingestion/LICENSE` |
| DataHub | `acryl-datahub` 1.7.0.14 (P 2026-09-29); GH v1.7.0.1 | Apache-2.0 | 2026-10-04 | 12,791 | Fully Apache-2.0. Heavy (GMS, Kafka, OpenSearch, MySQL). Accepts OpenLineage. | H | defer (fallback if the OpenMetadata license is unacceptable) | E, P |
| Great Expectations (GX Core) | **1.24.0** (2026-10-07) | Apache-2.0 | DD | ~11,867 (DD) | **Stewardship moved to Fivetran** (announced 2026-05-13). The repo is now `fivetran/great_expectations`. GX Cloud went to FICO. | M | adopt-optional | P, DD, [Fivetran PR](https://www.fivetran.com/press/fivetran-to-become-steward-of-the-great-expectations-open-source-community-and-gx-core-project) |
| Soda Core | 4.26.0 (2026-10-06) | **Elastic-2.0 (ELv2)** per repo LICENSE; PyPI says "Proprietary" | 2026-10-09 | 2,437 | **4.x is source-available, not OSS.** v3.x (last 3.5.6, 2025-09) license is **unverified** here. | L | **reject** (license) | E, P, R `sodadata/soda-core/main/LICENSE` |
| Pandera | **0.34.1** (2026-10-06) | MIT | 2026-10-09 | 4,478 | Dataframe schemas and checks for pandas, Polars, PySpark and Ibis. Lightweight. | L | **adopt** (see ADR-0011) | E, P |

## 9. Platform services

| Component | Latest stable (date) | License | Last push | Stars | Notes | Ops | Verdict | Sources |
|---|---|---|---|---|---|---|---|---|
| **Keycloak** | **26.8.0** (M 2026-10-01); GH 26.7.4 (2026-09-16) | Apache-2.0 | 2026-10-07 | 37,169 | OIDC for Polaris, Superset, JupyterHub, MLflow, RustFS, Grafana and the control plane. | M | **adopt** | E, M `org/keycloak/keycloak-core` |
| Prometheus | v3.15.0 (2026-09-25); v3.13.4 (2026-10-02, maintenance branch) | Apache-2.0 | 2026-10-06 | 66,389 | Polaris, Trino (JMX exporter), Dagster and RustFS expose metrics. | L | **adopt** | E, D |
| Grafana | v13.2.3 (2026-09-29) | **AGPL-3.0** | 2026-10-09 | 77,187 | Run it as an unmodified separate container; see licensing.md. | L | **adopt-optional** (Full profile, opt-in) | E, D, [licensing](https://grafana.com/licensing/) |
| OpenTelemetry Collector | v0.162.0 (2026-09-28) | Apache-2.0 | 2026-10-08 | 7,644 | Pre-1.0 versioning, but widely deployed. | L | **adopt** | E, D |
| FastAPI | **0.143.0** (P 2026-10-08) | MIT | 2026-10-08 | 102,885 | Control-plane framework. | L | **adopt** | E, P |

---

## Surprises and risks found during research

1. **MinIO community edition is dead.** The repo README says "no longer maintained", the last release was 2025-10-15 and no Docker Hub tags are left. Anything still pinned to `minio/minio` (most lakehouse tutorials) is now a supply-chain risk.
2. **Soda Core 4.x is ELv2**, not Apache-2.0. PyPI declares it "Proprietary".
3. **OpenMetadata's ingestion framework is source-available** (Collate Community License), even though the server repo root is Apache-2.0.
4. **Fivetran now controls or stewards dbt, GX Core and (formerly) SQLMesh.** SQLMesh has since moved to the Linux Foundation. This vendor concentration matters for how we position transformation and data quality.
5. **The Spark 4.2 and Iceberg compat gap:** Spark 4.2.0 has shipped, but Iceberg 1.12.0 has no 4.2 runtime. Pin Spark 4.1.x.
6. **Iceberg v3 is uneven across engines.** DuckDB accepts `format-version` 3 for writes, and Trino 483 marks v3 as experimental with no UPDATE, DELETE or OPTIMIZE. **Default all tables to v2** until Trino catches up.
7. **DuckDB writes positional deletes only** (merge-on-read). Tables written by Spark with `write.delete.mode=copy-on-write` will make DuckDB UPDATE and DELETE **fail**. Standardise on merge-on-read table properties.
8. **The Trino release gap:** no release since 483 (2026-07-18) per Maven and Docker Hub. This is probably normal variance, but watch it.
9. **Credential vending with RustFS** through Polaris (STS AssumeRole) is **unverified**. Polaris 1.8 added `--no-sts` handling for S3-compatible stores; a spike is needed (ADR-0004).
