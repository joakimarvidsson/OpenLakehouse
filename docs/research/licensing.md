# Licensing analysis for OpenLakehouse

Status: research note, 2026-10-11. **This is not legal advice.** Have counsel review it before the first public release.

## Goal

The OpenLakehouse **core** is the control plane, UI, Compose files, Helm charts later, and glue code. The goal is to license the core permissively (**Apache-2.0** recommended, to match Iceberg, Polaris, RustFS, Trino and Spark). Third-party services run as **separate, unmodified containers** pulled from upstream registries. We do not copy their code into our repo or our images.

## License inventory (from the repo LICENSE or package metadata; see component-matrix.md for URLs)

| Category | Components |
|---|---|
| **Permissive** (Apache-2.0 / MIT / BSD) | Iceberg, pyiceberg, iceberg-rust, Polaris, Lakekeeper, Gravitino, Unity Catalog OSS, Nessie, DuckDB (MIT), Trino, Spark, Doris, StarRocks, RustFS, SeaweedFS, Dagster, Prefect, Airflow, dbt-core (Apache-2.0), SQLMesh, dlt, Kafka, Flink, Debezium, MLflow, Feast, Ray, Marimo, JupyterLab/Hub (BSD-3), Superset, DataHub, Marquez, OpenLineage, GX Core, Pandera (MIT), Keycloak, Prometheus, OTel, Ollama (MIT), llama.cpp (MIT), vLLM, FastAPI (MIT), React (MIT), Vite (MIT), Postgres (PostgreSQL License) |
| **Strong copyleft, network** (AGPL-3.0) | **Grafana** (AGPL since 2021, per [grafana.com/licensing](https://grafana.com/licensing/)), **MinIO** (AGPL and unmaintained), **Garage** (AGPL) |
| **Source-available** (not OSI) | **Redpanda** core (BSL-1.1 with a "Streaming or Queuing Service" restriction), **Soda Core 4.x** (Elastic License 2.0), **OpenMetadata ingestion framework** (Collate Community License 1.0, which excludes competing SaaS/PaaS), the **dbt Fusion distribution** (proprietary plus ELv2 components; dbt-core itself is Apache-2.0) |
| **Proprietary or freemium** | Ilum (listed as "Freemium, Proprietary"; no primary license file found), MinIO AIStor Free/Enterprise |

Evidence for the flagged items:
- Redpanda BSL: `https://raw.githubusercontent.com/redpanda-data/redpanda/dev/licenses/bsl.md`
- Soda ELv2: `https://raw.githubusercontent.com/sodadata/soda-core/main/LICENSE`. PyPI `soda-core` 4.26.0 has `license: Proprietary`.
- OpenMetadata: `https://raw.githubusercontent.com/open-metadata/OpenMetadata/main/ingestion/LICENSE` (Collate Community License). The root `LICENSE` is Apache-2.0. PyPI `openmetadata-ingestion` has carried the Collate license since at least 1.9.0.0.
- MinIO: E (ecosyste.ms) license `agpl-3.0`. The README says "THIS REPOSITORY IS NO LONGER MAINTAINED".
- Grafana and Garage: E license `agpl-3.0`.

### Notebook image dependencies (2026-10-11, ADR-0019)
Only in the `openlakehouse/notebooks` image (not in the API image): `marimo` 0.25.1 (Apache-2.0) and
`altair` 6.3.0 (BSD-3-Clause), checked from installed package metadata; pandas, pyarrow, duckdb and numpy
are the versions already pinned for the API. New transitive packages: loro, narwhals, jedi, parso,
pymdown-extensions, jsonschema, jsonschema-specifications, referencing, rpds-py (MIT); msgspec, pyzmq,
markdown, websockets (BSD-3-Clause); itsdangerous (BSD-3-Clause); pygments (BSD-2-Clause); docutils
(public domain core, with BSD-2-Clause/Python-licensed parts per its COPYING). The marimo frontend bundle
ships inside the wheel (its third-party JS notices are in the package). No copyleft obligations arise;
all are used unmodified.

### Python dependencies added for ingestion connectors (2026-10-11, ADR-0016)
`dlt` 1.31.0 (Apache-2.0), `PyMySQL` 1.2.3 (MIT) and `pypdf` 7.4.2 (BSD-3-Clause), checked from installed package metadata. New
transitive packages: croniter, humanize, pathvalidate, pendulum, pytz, rich-argparse, setuptools,
sqlglot, tomlkit (MIT); gitpython, gitdb, smmap, semver (BSD-3-Clause); giturlparse, jsonpath-ng,
requirements-parser (Apache-2.0); simplejson (MIT OR AFL-2.1); orjson (Apache-2.0 OR MIT, with
MPL-2.0 file-level parts — weak copyleft, used unmodified, so no obligation beyond notices).

### Test-only fixture images (2026-12-14)
`mysql:8.4.9` (MySQL Community Server, GPL-2.0 with the FOSS exception) and `quay.io/keycloak/keycloak:26.8.2`
(Apache-2.0) run only in `infra/compose/docker-compose.test.yml` for the e2e suites. They are pulled unmodified,
never built into, linked with or shipped in an OpenLakehouse image, so the GPL places no obligation on the
project. The platform talks to MySQL through PyMySQL (MIT).

### Full profile: Dagster and Marquez (2026-10-11, ADR-0017)
Checked from installed package metadata (PyPI) and the image labels/repositories:
- `dagster`, `dagster-graphql`, `dagster-webserver`, `dagster-pipes`, `dagster-shared` 1.13.35 and
  `dagster-postgres` 0.29.35: Apache-2.0. Part of the API image (workspace member
  `packages/orchestration-dagster`); only the full profile runs them.
- Marquez API and web images `marquezproject/marquez{,-web}:0.51.1`: Apache-2.0 (unmodified images,
  configuration mounted at runtime).
- New transitive Python packages: backoff, coloredlogs, docstring-parser, filelock, gql, graphene,
  graphql-core, graphql-relay, humanfriendly, platformdirs, tabulate, tomli, universal-pathlib (MIT);
  grpcio, grpcio-health-checking, multidict, propcache, requests-toolbelt, toposort, watchdog, yarl
  (Apache-2.0); structlog (MIT OR Apache-2.0); antlr4-python3-runtime, jinja2, protobuf (BSD);
  pathlib-abc (PSF-2.0); tqdm (MPL-2.0 AND MIT — weak copyleft, used unmodified).
- **psycopg2-binary 2.9.13: LGPL-3.0 with exceptions** (pulled in by dagster-postgres). Used as an
  unmodified, dynamically loaded library, which LGPL permits in an Apache-2.0 distribution; the
  binary wheel also bundles libpq (PostgreSQL License) and OpenSSL (Apache-2.0). Notices must ship
  with images we distribute. Flagged here because it is the only LGPL component so far.

### Full profile: Trino and Spark engines (2026-10-11, ADR-0018)
Checked from installed package metadata (PyPI), Maven Central POMs and the image repositories:
- Trino image `trinodb/trino:483`: Apache-2.0 (unmodified image; configuration mounted read-only).
- Spark base image `apache/spark:4.1.3-scala2.13-java21-python3-ubuntu`: Apache-2.0 (Ubuntu base
  packages under their own licenses, used unmodified). Our image `openlakehouse/spark` adds
  `org.apache.iceberg:iceberg-spark-runtime-4.1_2.13:1.12.0` and `iceberg-aws-bundle:1.12.0`
  (Apache-2.0; the AWS bundle shades the AWS SDK v2, Apache-2.0). Images we distribute must carry
  the bundled NOTICE files.
- API Python dependencies: `trino` 0.340.0 (Apache-2.0), `sqlglot` 30.22.0 (MIT, now a direct
  dependency); new transitive `lz4` 4.4.5 (BSD-3-Clause) and `tzlocal` 5.4.4 (MIT).
- `pyspark-client` 4.1.3 (Apache-2.0), `grpcio-status` 1.84.0 (Apache-2.0),
  `googleapis-common-protos` 1.75.5 (Apache-2.0): test image at first, API image since ADR-0021.

### Dashboards and table maintenance (2026-10-11, ADR-0020, ADR-0021)
- Web: `echarts` 6.1.0 (Apache-2.0) with its dependencies `zrender` 6.1.0 (BSD-3-Clause) and `tslib`
  2.3.0 (0BSD), checked from `package-lock.json` metadata and the packages' LICENSE files. Bundled
  unmodified into the web image (lazy Dashboards chunk); ECharts' NOTICE (Apache Software Foundation
  attribution) must ship with the web image we distribute. Alternatives considered: Plotly.js (MIT),
  Vega/Vega-Lite (BSD-3-Clause), Recharts (MIT) — all permissive too; the choice was on size and
  canvas rendering, not licence.
- API: `pyspark-client` 4.1.3, `grpcio-status` 1.84.0, `googleapis-common-protos` 1.75.5 (all
  Apache-2.0) moved from the test image into the API image (Spark compaction in the full profile).
  pyiceberg (already pinned, Apache-2.0) provides snapshot expiry; no new dependency for the lite path.

### Machine learning (2026-10-17, ADR-0022)
Checked from installed package metadata (and the LICENSE file where the metadata is vague):
- MLflow server image `openlakehouse/mlflow` (our build, 94 packages): `mlflow`, `mlflow-skinny`, `mlflow-tracing`
  3.17.1 (Apache-2.0), boto3 1.43.114 (Apache-2.0), Flask, FastAPI, uvicorn, gunicorn, SQLAlchemy, alembic
  (MIT/BSD), huey 3.4.0 (MIT per its repository; no licence in the wheel metadata, and the job runner it serves
  is disabled). A metadata scan for GPL/MPL/SSPL/BSL/ELv2 flagged only:
  - **psycopg / psycopg-binary 3.3.6: LGPL-3.0-only** (Postgres driver for the backend store). It is used
    unmodified as a dynamically loaded library, like psycopg2 in the full profile. Notices must ship with the
    image.
  - certifi (MPL-2.0, weak copyleft, unmodified data file; already in the API image).
- API image (`packages/ml`): `mlflow-skinny` 3.17.1 (Apache-2.0), scikit-learn 1.9.1 (BSD-3-Clause), scipy 1.18.1
  (BSD-3-Clause), skops 0.16.0 (MIT, per `licenses/LICENSE`; the metadata says only "OSI Approved"), lightgbm
  4.7.0 (MIT), `xgboost-cpu` 3.4.1 (Apache-2.0), catboost 1.2.10 (Apache-2.0). New transitive packages:
  - Apache-2.0: databricks-sdk 0.153.0, google-auth 2.62.0, opentelemetry-proto/-sdk 1.45.1,
    opentelemetry-semantic-conventions 0.66b1 and importlib-metadata 9.0.1. mlflow-skinny depends on these; no
    external service is called.
  - BSD: cloudpickle, joblib, threadpoolctl, contourpy, cycler, kiwisolver, prettytable, pyasn1, pyasn1-modules
    and sqlparse.
  - MIT: fonttools, graphviz (the Python wrapper only, not the Graphviz binaries), plotly, wcwidth and zipp.
  - pillow is MIT-CMU (HPND).
  - matplotlib 3.11.2 is under the PSF-based matplotlib licence. catboost pulls it in, together with plotly and
    graphviz.
- PyTorch (ADR-0040): torch 2.15.0 CPU wheels. Its metadata lists Apache-2.0, Apache-2.0 WITH LLVM-exception,
  BSD-2/3-Clause, BSL-1.0 (the Boost Software License, permissive; not the Business Source License, whose SPDX id
  is BUSL-1.1), ISC, MIT and Zlib. New transitive packages sympy 1.14.0, mpmath 1.3.0 and networkx 3.7 are
  BSD-3-Clause. CUDA builds (`./olh gpu enable`) add NVIDIA's CUDA runtime wheels under the NVIDIA Software License,
  which permits redistribution in applications; they are built on the operator's host and never published.
- System package `libgomp1` 12.2.0-14+deb12u1 (GCC runtime library: GPL-3.0 with the GCC Runtime Library
  Exception, which allows linking from non-GPL programs) in the API image, for LightGBM and XGBoost OpenMP.
- No GPU/CUDA libraries: `xgboost-cpu` instead of `xgboost` avoids bundling NVIDIA NCCL (NVIDIA licence).

## What AGPL means for us

AGPL-3.0 §13 adds a network-use clause to the GPL. If you **modify** the program and let users interact with it over a network, you must offer those users the source of *your modified version*. The copyleft reaches the AGPL program and works based on it. It does not reach independent programs that only talk to it over HTTP or a socket (the "mere aggregation" and separate-program reading).

| Pattern | Risk to the Apache-2.0 core | Recommendation |
|---|---|---|
| Run the **unmodified upstream** `grafana/grafana` image as its own container. The core talks to it over HTTP and provisions it with JSON/YAML files. | **Low.** These are separate programs. Dashboards and provisioning files are our data, not derived code (dashboards we author can be Apache-2.0). | **Allowed.** It is opt-in in the Full profile. Document it in NOTICE/THIRD_PARTY. |
| Shipping a Compose file that *references* an AGPL image (the user pulls it) | Low. We do not distribute the binary. | Allowed. Name the license in the docs. |
| Publishing **our own** image that bundles Grafana, or redistributing Grafana binaries | Medium. We become an AGPL distributor and must provide the corresponding source for that image. | Avoid. Use upstream images. |
| **Patching** Grafana (forks, rebranding, embedded code) and exposing it to users | **High.** We must publish the modified source under AGPL to all network users. | **Do not.** Use plugins and provisioning instead. (Plugin licensing varies, and the plugin SDK license is **unverified**.) |
| Importing AGPL **libraries** into the control plane (Go/Python/JS) | **High.** This could make the core a derivative work. | **Prohibited.** Enforce with a CI license scanner. |
| Embedding Grafana panels in the React UI through an iframe or links | Low. Separate program, HTTP interaction. | Allowed. |

The same rules apply to Garage (if a user chooses it) and to any legacy MinIO deployment. Neither is a default.

## What source-available licenses mean for us

- **BSL / ELv2 / Collate CLA** forbid offering the software *as a competing hosted service*. A self-hosted user is usually fine. But OpenLakehouse aims to be "fully open source", and downstream MSPs and hosting partners **could** be the restricted party. We therefore keep these components **out of the default distribution**:
  - Redpanda → **reject**; use Apache Kafka (KRaft).
  - Soda Core 4.x → **reject**; use Pandera, with GX Core as an option (ADR-0011).
  - OpenMetadata → allowed only as an **opt-in profile** with a visible notice. It is not the default lineage sink (ADR-0012).
  - dbt: depend on **dbt-core (Apache-2.0)** only. Do not ship or require the Fusion distribution.

## Policy proposal (to put in CONTRIBUTING.md later)

1. Core code: **Apache-2.0** with a NOTICE file. Contributions under the DCO.
2. Default profiles may include only permissive (OSI) components. AGPL services are allowed only as unmodified, separately run upstream images, and they must be opt-in.
3. Source-available components need an ADR and an explicit opt-in flag (`--profile openmetadata`, etc.), plus a banner in the UI.
4. CI runs a license scan (e.g., `pip-licenses`, `license-checker` for npm, and `syft`/`grype` SBOM for images). The build fails on AGPL/GPL/SSPL/BSL/ELv2 in **core** dependency trees.
5. Recheck licenses every quarter. 2025–2026 already brought several changes: MinIO archived, Soda 4 moved to ELv2, the GX stewardship change, the dbt/Fivetran merger, and SQLMesh moving to the LF.

## Open questions (unverified)
- The license of Grafana plugin SDKs and whether bundling a custom Grafana plugin is affected.
- Whether any Superset or JupyterHub extension we would add pulls in GPL code.
- The exact ELv2 scope of the remaining dbt Fusion components after dbt Core v2 (Apache-2.0) shipped.

### Exchange rates (2026-12-26, ADR-0116)
- Euro foreign exchange reference rates, European Central Bank. The pipeline downloads them; 1,890 rows are in the repository for tests
  (`infra/compose/fixtures/ecb_rates.csv`, five of the columns, values unchanged).
- The ECB allows free reuse of its statistics when it is named as the source, and changes to the figures are said
  ([copyright notice](https://www.ecb.europa.eu/services/using-our-site/disclaimer/html/index.en.html)). The table comments do both.

### Countries of the world (2026-12-26, ADR-0125)
- World Development Indicators, World Bank, under [CC BY 4.0](https://datacatalog.worldbank.org/public-licenses#cc-by). The pipeline downloads them; the figures of 12
  countries and 3 groups since 2015 are in the repository for tests (`infra/compose/fixtures/world_bank_wdi.zip`, a part of the edition of December 16, 2026, values
  unchanged). The table comments name the source and the licence.
- The World Bank's metadata names the licence of each figure. Military spending has the terms of SIPRI, so we left it out.
- No new dependency: `openlakehouse-countries` uses `openlakehouse-api` and `httpx`, already in use.

### Banks of the United States (2026-12-26, ADR-0140)
- Banks, their quarters and failures of the Federal Deposit Insurance Corporation: a work of the United States government, listed as
  [public domain](https://catalog.data.gov/dataset/fdic-bankfind-suite-api) in the catalogue of its data. No key. Rows of 82 banks and 599 failures are in the repository for tests.

### Large economies and their forecasts (2026-12-26, ADR-0159)
- Key short-term economic indicators, consumer prices and the Economic Outlook of the [OECD](https://data-explorer.oecd.org): its [terms](https://www.oecd.org/en/about/terms-conditions.html) let
  everybody copy, share and adapt the data for any purpose, also commercial, with credit to the source. Every table names it. No key, about 60 requests an hour.
- Real answers from January 2025 on are in the repository for tests, unchanged (`infra/compose/fixtures/oecd_economies.zip`).
- No new dependency: `openlakehouse-economies` uses `openlakehouse-api` and `httpx`, already in use.

### Storms and earthquakes (2026-12-26, ADR-0161)
- [Storm Events Database](https://www.ncei.noaa.gov/stormevents/) of NOAA and the [earthquake catalogue](https://earthquake.usgs.gov/fdsnws/event/1/) of the US Geological Survey: works of the US
  government. The USGS [says](https://www.usgs.gov/information-policies-and-instructions/copyrights-and-credits) that its data is in the public domain and asks for credit. NOAA gives the files to
  everybody without terms or a key. Every table names both.
- Real rows of 2025 and 2026 are in the repository for tests, without the stories of the storms (`infra/compose/fixtures/noaa_usgs_hazards.zip`).
- Not used: FEMA's disaster declarations. Its [terms](https://www.fema.gov/about/openfema/terms-conditions) count every request as consent, which a person has to give.
- No new dependency: `openlakehouse-hazards` uses `openlakehouse-api` and `httpx`, already in use.

### US counties (2026-12-26, ADR-0162)
- Income and output: [Bureau of Economic Analysis](https://apps.bea.gov/regional/downloadzip.htm). What is on its site is [in the public domain](https://www.bea.gov/help/faq/147) unless it says
  otherwise, and it asks for credit. The files need no key; only its API has terms to accept, and it is not used.
- People: [Census Bureau](https://www2.census.gov/programs-surveys/popest/datasets/), a work of the US government. House prices of counties: [FHFA](https://www.fhfa.gov/data/hpi), as in ADR-0143.
- Real rows of six years are in the repository for tests (`infra/compose/fixtures/us_counties.zip`).
- Not used: unemployment by county from the Bureau of Labor Statistics, whose terms a person has to accept.
- No new dependency: `openlakehouse-counties` uses `openlakehouse-api`, `httpx` and `openpyxl`, already in use.

### Emissions of countries (2026-12-26, ADR-0163)
- The file is by [Our World in Data](https://github.com/owid/co2-data), CC BY 4.0. It says that the terms of each original source hold too, so only columns of two sources are loaded:
  the [Global Carbon Budget](https://globalcarbonbudget.org/) (CC BY 4.0) and [Jones et al., National contributions to climate change](https://zenodo.org/records/16640595) (CC BY 4.0), and the people.
- Credit is in the description of every table. Changes and shares are calculated here, and the description says so.
- Not loaded: the columns about energy (Energy Institute, EIA) and output (Maddison Project), whose terms differ.
- Real rows of a selection of years are in the repository for tests (`infra/compose/fixtures/emissions.zip`).
- No new dependency: `openlakehouse-emissions` uses `openlakehouse-api` and `httpx`, already in use.

### TabICL, a foundation model for tables (2026-12-27, ADR-0177)
- [tabicl](https://github.com/soda-inria/tabicl) 2.2.1: BSD-3-Clause. The [weights](https://huggingface.co/jingang/TabICL) of version 2 (`tabicl-classifier-v2-20260212.ckpt`, `tabicl-regressor-v2-20260212.ckpt`):
  BSD-3-Clause, no sign-in and no terms to accept. They are not in the repository or the images; an installation fetches them when they are first used.
- New transitive packages: einops 0.8.2 and truststore 0.10.5 (MIT), huggingface-hub 2.8.0, hf-xet 1.8.2 and tokenizers 1.0.1 (Apache-2.0), httpx2 and httpcore2 2.18.2 (BSD-3-Clause).
- Not used: TabPFN 2.5 and 3, whose weights are for non-commercial use only.

### US businesses and jobs (2026-12-27, ADR-0210)
- [County Business Patterns](https://www.census.gov/programs-surveys/cbp.html) of the US Census Bureau: a work of the US government, public domain. The files of `www2.census.gov` need no key. The terms of the Bureau's API do not apply,
  because the pipeline does not use it. The source stands in the comment of each table and on the dashboard.
- The names of industries are those of the Bureau's lists for this survey.
- Real rows of 2015, 2022 and 2023 are in the repository for tests (`infra/compose/fixtures/us_businesses.zip`). The files of states and the country lack there the columns by size of business, which are not used.
- No new dependency: `openlakehouse-businesses` uses `openlakehouse-api` and `httpx`, already in use.

### pytest-xdist (2026-12-27)
`pytest-xdist` 3.9.0 and its `execnet` are MIT. They run the unit tests side by side, in development and in CI only, and are in no image.

### War and organized violence (2026-12-27, ADR-0215)
- [Georeferenced Event Dataset 26.1 and Candidate Events](https://ucdp.uu.se/downloads/) of the Uppsala Conflict Data Program: CC BY 4.0, no key. Each table and the dashboard name the source, the licence, what was changed (codes in words, countries of today), and the articles to cite: Davies, Pettersson and Öberg (2026), doi.org/10.1093/jopres/xjag046, and Sundberg and Melander (2013).
- The files also hold headlines of news agencies, which are not UCDP's. The pipeline never stores them, and they are empty in the test data.
- 3,652 real events are in the repository for tests (`infra/compose/fixtures/conflicts.zip`).
- No new dependency: `openlakehouse-conflicts` uses `openlakehouse-api` and `httpx`, already in use.

### Refugees and asylum (2026-12-27, ADR-0217)
- [Refugee Population Statistics Database](https://www.unhcr.org/refugee-statistics/) of the UN Refugee Agency (UNHCR): CC BY 4.0 by its [terms of use of datasets](https://www.unhcr.org/terms-use-datasets), no key. Each table and the dashboard name the source, the licence, the terms and what was changed, and say that UNHCR does not endorse it.
- The terms say that data of other organizations can have other conditions. The same service has figures of the Internal Displacement Monitoring Centre and of UNRWA. They are not loaded.
- About 27,800 real rows are in the repository for tests (`infra/compose/fixtures/refugees.zip`).
- No new dependency: `openlakehouse-refugees` uses `openlakehouse-api` and `httpx`, already in use.

### Prices of medicines (2026-12-27, ADR-0228)
- [National Average Drug Acquisition Cost](https://data.medicaid.gov/nadac) of the US Centers for Medicare & Medicaid Services: the catalogue marks each year as a work of the US government or as [public domain](https://www.usa.gov/publicdomain/label/1.0/), no key.
- About 3,400 real rows of 18 medicines are in the repository for tests (`infra/compose/fixtures/us_medicines.zip`), and 8 entries of the catalogue.
- No new dependency: `openlakehouse-medicines` uses `openlakehouse-api` and `httpx`, already in use.

### How Americans live (2026-12-28, ADR-0232)
- [American Community Survey](https://www.census.gov/programs-surveys/acs) of the US Census Bureau, summary files on `www2.census.gov`: a work of the US government, public domain, no key. The Bureau's API is not used, because its terms bind whoever uses it.
- Real rows of three editions for 100 cities, all states and all counties are in the repository for tests (`infra/compose/fixtures/us_households.zip`).
- No new dependency: `openlakehouse-households` uses `openlakehouse-api` and `httpx`, already in use.

### How the planet changes (2026-12-28, ADR-0238)
- [NOAAGlobalTemp](https://www.ncei.noaa.gov/products/land-based-station/noaa-global-temp), [trends in atmospheric gases](https://gml.noaa.gov/ccgg/trends/) and [sea level](https://www.star.nesdis.noaa.gov/socd/lsa/SeaLevelRise/) of NOAA: works of the US government, "made freely available to the public". They ask to be named, and the CO2 of 1958 to 1974 is by the Scripps Institution of Oceanography. The names stand in the comments of the tables.
- [Sea Ice Index](https://nsidc.org/data/g02135) of the National Snow and Ice Data Center: free to use, on condition that it is cited. The citation stands in the comment of the table.
- The files of 2026-12-28 are in the repository for tests (`infra/compose/fixtures/planet.zip`).
- No new dependency: `openlakehouse-planet` uses `openlakehouse-api` and `httpx`, already in use.

### Population of the world (2026-12-28, ADR-0240)
- [World Population Prospects](https://population.un.org/wpp/) of the United Nations, Department of Economic and Social Affairs, Population Division: "made available under a Creative Commons license CC BY 3.0 IGO", as its files say. The source, the licence and what was changed stand in the comment of each table. The UN does not endorse this platform.
- A part of the files of 2024 is in the repository for tests (`infra/compose/fixtures/un_population.zip`): the world, two regions and eight countries with all figures, the others with their people only.
- No new dependency: `openlakehouse-population` uses `openlakehouse-api` and `httpx`, already in use.

### Rocket launches and objects in orbit (2026-12-28, ADR-0241)
- [GCAT, the General Catalog of Artificial Space Objects](https://planet4589.org/space/gcat/) by J. McDowell: "GCAT is released under the Creative Commons CC-BY licence", CC BY 4.0 on its first page. The citation it asks for, the licence and what was changed stand in the comment of each table.
- A part of its rows is in the repository for tests (`infra/compose/fixtures/space.zip`): 181 launches, 564 objects, and their sites, rockets and organizations.
- No new dependency: `openlakehouse-space` uses `openlakehouse-api` and `httpx`, already in use.
- [NASA Exoplanet Archive](https://exoplanetarchive.ipac.caltech.edu/) (2027-01-02, ADR-0262), operated by Caltech under contract with NASA: its pages state no licence for the table of planets and ask for an acknowledgment, which each table comment gives. The values are facts from published studies. 78 lines of its answer, 1.2% of the table, are in `infra/compose/fixtures/space.zip` for tests; the whole table is not in the repository.

### Wealth of US households (2026-12-28, ADR-0244)
- [Distributional Financial Accounts](https://www.federalreserve.gov/releases/z1/dataviz/dfa/) of the Board of Governors of the Federal Reserve System. Its [disclaimer](https://www.federalreserve.gov/disclaimer.htm) says that information on the site is in the public domain unless told otherwise, and asks to be cited. The source stands in the comment of each table.
- The six files that are read are in the repository for tests (`infra/compose/fixtures/wealth.zip`, 0.4 MB).
- No new dependency: `openlakehouse-wealth` uses `openlakehouse-api` and `httpx`, already in use.

### US border crossings (2026-12-28, ADR-0247)
- [Border Crossing Entry Data](https://data.bts.gov/Research-and-Statistics/Border-Crossing-Entry-Data/keg4-3bc2) of the Bureau of Transportation Statistics, counted by US Customs and Border Protection. Its page and its metadata say "Public Domain". The source stands in the comment of each table.
- All counts of eleven border crossings are in the repository for tests (`infra/compose/fixtures/borders.zip`, 0.2 MB).
- No new dependency: `openlakehouse-borders` uses `openlakehouse-api` and `httpx`, already in use.

### Hurricanes (2026-12-28, ADR-0248)
- [HURDAT2](https://www.nhc.noaa.gov/data/) and the best tracks of the National Hurricane Center. The [disclaimer](https://www.weather.gov/disclaimer) of the National Weather Service: "in the public domain, unless specifically noted otherwise, and may be used without charge for any lawful purpose", but changed content must not be shown as official. Each table says that it is not official information.
- IBTrACS, which has all oceans, is not used: for commercial use it points to Resolution 40 of the World Meteorological Organization, which lets countries set conditions.
- `coasts.json` (0.3 MB) has shapes of `us-atlas` (US Census Bureau) and `world-atlas` (Natural Earth), both in the public domain and both already in use.
- The tracks since 1975 in the Atlantic and a part of those in the Pacific are in the repository for tests (`infra/compose/fixtures/hurricanes.zip`, 0.3 MB).
- No new dependency: `openlakehouse-hurricanes` uses `openlakehouse-api` and `httpx`, already in use.

### What is in food (2026-12-28, ADR-0250)
- [FoodData Central](https://fdc.nal.usda.gov/) of the US Department of Agriculture: "in the public domain and they are not copyrighted. They are published under CC0 1.0 Universal". The Department asks to be named as the source, and each table names it.
- The packaged foods of the makers (450 MB) are not read.
- 670 foods are in the repository for tests (`infra/compose/fixtures/foods.zip`, 0.6 MB).
- The Daily Values are those of the Food and Drug Administration, [21 CFR 101.9](https://www.ecfr.gov/current/title-21/chapter-I/subchapter-B/part-101/subpart-A/section-101.9), public domain.
- No new dependency: `openlakehouse-foods` uses `openlakehouse-api` and `httpx`, already in use.

### Daily money of the US government (2026-12-28, ADR-0251)
- The [Daily Treasury Statement](https://fiscaldata.treasury.gov/datasets/daily-treasury-statement/) is work of the US government. The service has no key, and the debt and the budget come from it already (ADR-0127, ADR-0150).
- 57,626 lines of 324 days are in the repository for tests (`infra/compose/fixtures/us_debt.zip`).
- No new dependency.

### US mortgages (2026-12-28, ADR-0257)
- [HMDA Data Browser](https://ffiec.cfpb.gov/data-browser/) of the Consumer Financial Protection Bureau and the FFIEC: US federal agencies publish it because the Home Mortgage Disclosure Act says so, without a key. Its [documentation](https://ffiec.cfpb.gov/documentation/api/data-browser/) names no licence and no terms. Works of the US government have no copyright in the United States (17 U.S.C. § 105). The source stands in the comment of each table.
- Only counts and sums are read. Records of single applications, which have no names but could point to a person, are not.
- The counts of 2024 and 2025 for all states and 12 lenders are in the repository for tests (`infra/compose/fixtures/mortgages.zip`, 0.3 MB).
- No new dependency.

### Occupations and AI (2026-12-28, ADR-0253)
- [O*NET 31.1 Database](https://www.onetcenter.org/license_db.html) of the US Department of Labor: CC BY 4.0. It asks for its credit line and a note on changes, and each table has both. O*NET is a trademark of USDOL/ETA.
- [Anthropic Economic Index](https://huggingface.co/datasets/Anthropic/EconomicIndex): "Data released under CC-BY, code released under MIT License". Only the measures by occupation and task are read (`labor_market_impacts`, `robot_exposure`), and no conversations.
- 50 occupations are in the repository for tests (`infra/compose/fixtures/occupations.zip`, 0.4 MB).
- No new dependency.

### International football (2026-12-27, ADR-0213)
- [International football results](https://github.com/martj42/international_results) by Mart Jürisoo and contributors: CC0 1.0, no key. The source stands in the comment of each table and on the dashboard, although the licence does not ask for it.
- 3,332 real matches with their goals and shootouts are in the repository for tests (`infra/compose/fixtures/football.zip`).
- The weights of the [World Football Elo Ratings](https://en.wikipedia.org/wiki/World_Football_Elo_Ratings) are a published method. No rating of that site is copied.
- No new dependency: `openlakehouse-football` uses `openlakehouse-api` and `httpx`, already in use.

### US nonprofits (2026-12-27, ADR-0212)
- [Exempt Organizations Business Master File](https://www.irs.gov/charities-non-profits/exempt-organizations-business-master-file-extract-eo-bmf) of the Internal Revenue Service: a work of the US government, public domain, without a key. The source stands in the comment of each table and on the dashboard.
- `activities.csv` has the names of fields and activities as the guide of the IRS to these files prints them.
- 9,867 real rows are in the repository for tests (`infra/compose/fixtures/us_nonprofits.zip`). The columns with contact persons and streets are empty there, and the pipeline never stores them.
- No new dependency: `openlakehouse-nonprofits` uses `openlakehouse-api` and `httpx`, already in use.

### New homes in the USA (2026-12-27, ADR-0211)
- [Building Permits Survey](https://www.census.gov/construction/bps/) of the US Census Bureau: a work of the US government, public domain. The files of `www2.census.gov` need no key, and the terms of the Bureau's API do not apply. The source stands in the comment of each table and on the dashboard.
- Real files of 1980, 2010, 2024, 2025 and 2026 are in the repository for tests (`infra/compose/fixtures/us_building_permits.zip`), without changes.
- No new dependency: `openlakehouse-homes` uses `openlakehouse-api` and `httpx`, already in use.

### US climate (2026-12-27, ADR-0207)
- [NOAA Monthly U.S. Climate Divisional Database (nClimDiv)](https://catalog.data.gov/dataset/noaa-monthly-u-s-climate-divisional-database-nclimdiv): CC0 1.0 in the catalog of the US government. The agency asks to be
  [cited](https://www.ncei.noaa.gov/metadata/geoportal/rest/metadata/item/gov.noaa.ncdc:C00005/html): Vose, R. S. and others (2014), NOAA Monthly U.S. Climate Divisional Database (NClimDiv), counties and states, NOAA National Climatic
  Data Center, doi:10.7289/V5M32STR. The source stands in the comment of each table and on the dashboard.
- The names of the counties (`domains/climate/src/openlakehouse_climate/counties.txt`) are those of the US Census Bureau, public domain.
- Real lines of 18 counties and five areas are in the repository for tests (`infra/compose/fixtures/us_climate.zip`).
- No new dependency: `openlakehouse-climate` uses `openlakehouse-api` and `httpx`, already in use.

### Security flaws and attacks (2026-12-27, ADR-0204)
- [National Vulnerability Database](https://nvd.nist.gov/general/FAQ-Sections/General-FAQs): a work of the US government in the public domain. It asks for the notice that it does not endorse a product, and changed data must not be
  shown as its own. Both stand in the comment of each table.
- [Known Exploited Vulnerabilities](https://www.cisa.gov/known-exploited-vulnerabilities-catalog) of CISA: CC0 1.0. No logo or seal is used.
- [EPSS](https://www.first.org/epss/faq) of FIRST and Empirical Security: "free to use", credit is requested.
- [CVE](https://www.cve.org/Legal/TermsOfUse) and [CWE](https://cwe.mitre.org/about/termsofuse.html): free to use and copy with the copyright notice of The MITRE Corporation.
  "CWE is free to use by any organization or individual for any research, development, and/or commercial purposes, per these CWE Terms of Use. Accordingly, The MITRE Corporation hereby grants you a non-exclusive, royalty-free
  license to use CWE for research, development, and commercial purposes. Any copy you make for such purposes is authorized on the condition that you reproduce MITRE's copyright designation and this license in any such copy."
  The tests hold the names and the start of each description. Copyright 2006-2026, The MITRE Corporation.

### AI models, chips and data centers (2026-12-27, ADR-0194)
- Tables of [Epoch AI](https://epoch.ai/data): "free to use, distribute, and reproduce provided the source and authors are credited" under CC BY 4.0. The credit stands in the comment of each table and on the dashboard. The
  tests hold a part of the rows with the same credit.
- [Results of other projects](https://epoch.ai/benchmarks/use-this-data) in the archive of benchmarks keep their own licences. Their files (`*_external.csv`) are never read. The Epoch Capabilities Index is Epoch AI's own number.

### Federal Register (2026-12-27, ADR-0193)
- Documents of the [Federal Register](https://www.federalregister.gov/), asked for through its public interface without a key. [1 CFR 2.6](https://www.law.cornell.edu/cfr/text/1/2.6): any person may reproduce or republish
  its material without restriction. No logo or seal is used.

### US health data (2026-12-27, ADR-0189)
- Data sets of the Centers for Disease Control and Prevention on `data.cdc.gov`: PLACES county data, provisional drug overdose deaths (`xkb8-kh2a`, `gb4e-yj24`) and quarterly death rates (`489q-934x`). The record of
  each data set says "Public Domain" or "Public Domain U.S. Government". The CDC [asks](https://www.cdc.gov/other/agencymaterials.html) to name it as the source and not to suggest that it endorses anything: every table
  names it. No logo is used.

### US colleges (2026-12-27, ADR-0187)
- Raw data of the College Scorecard of the US Department of Education. It is a work of the US government, which has no copyright in the USA (17 U.S.C. 105), and the Department
  [says](https://www.ed.gov/about/ed-overview/required-notices/website-policies/copyright-status-notice) that information on its website is in the public domain. No key and no terms to accept for the files.
  The programming interface asks for a key and is not used. Every table names the source.
- The Department hides figures with few people behind them. They stay empty here.
- Real rows are in the repository for tests (`infra/compose/fixtures/us_colleges.zip`: the colleges of DC, DE, RI, VT and WY since 2021, only the columns that are used).
- No new dependency: `openlakehouse-colleges` uses `openlakehouse-api` and `httpx`, already in use.


### US moves and incomes (2026-12-27, ADR-0186)
- Statistics of Income of the US Internal Revenue Service: migration data and county income data. The service [says](https://www.irs.gov/about-irs/use-of-content-from-irsgov) that content made by federal employees has
  no copyright and may be copied freely, and asks to be named, which every table does. No key.
- The source leaves out or merges groups with few tax returns, so nobody can be found in it. Those figures stay empty here.
- Real rows are in the repository for tests (`infra/compose/fixtures/us_moves.zip`: the state files since 2021 as they are, and the county files of five states).
- No new dependency: `openlakehouse-moves` uses `openlakehouse-api` and `httpx`, already in use.


### US air quality (2026-12-27, ADR-0184)
- AirData files of the US Environmental Protection Agency. The agency [says](https://www.epa.gov/outdoor-air-quality-data/do-i-need-request-permission-use-monitoring-data-and-graphics-airdata) that the monitoring data
  are public domain and may be used freely without a request. No key. It asks to be named, which every table does: US Environmental Protection Agency, Air Quality System Data Mart.
- The street address of a station is not loaded, because old stations stood at private homes.
- Real rows are in the repository for tests (`infra/compose/fixtures/us_air.zip`, four small states since 2020, and stations in Mexico).
- No new dependency: `openlakehouse-air` uses `openlakehouse-api` and `httpx`, already in use.


### US road deaths and vehicle recalls (2026-12-27, ADR-0181)
- Files of the Fatality Analysis Reporting System and of the recalls of the US National Highway Traffic Safety Administration: works of the US government. Its [terms](https://www.nhtsa.gov/about-nhtsa/terms-use)
  say that information on its site is public and may be distributed or copied. No key. Every table names the source.
- The files name nobody, but describe each person who died in detail. The number of the vehicle, the zip code and convictions of the driver, and the race of a person are not loaded, and Silver and Gold have
  people only in groups.
- Real rows are in the repository for tests (`infra/compose/fixtures/us_roads.zip`, four small states, only the columns that are used).
- No new dependency: `openlakehouse-roads` uses `openlakehouse-api` and `httpx`, already in use.


### US election money (2026-12-27, ADR-0176)
- [Bulk files](https://www.fec.gov/data/browse-data/?tab=bulk-data) of the US Federal Election Commission: works of the US government, without copyright in the USA. No key and no terms to accept. Every table
  names the source.
- One rule comes from the law ([52 U.S.C. 30111(a)(4)](https://www.fec.gov/updates/sale-or-use-contributor-information/)): names and addresses of individual contributors may not be sold or used to ask for
  gifts or for commercial purposes. The file with these gifts is not loaded, and the pipeline drops the columns with treasurers, addresses, employers, occupations and people who were paid before it stores
  anything.
- Real rows are in the repository for tests (`infra/compose/fixtures/us_elections.zip`), with these columns empty.
- No new dependency: `openlakehouse-elections` uses `openlakehouse-api` and `httpx`, already in use.


### Medicare and Medicaid (2026-12-27, ADR-0175)
- Datasets of the US [Centers for Medicare & Medicaid Services](https://data.cms.gov/): the catalogue gives each of them as a [work of the US government](https://www.usa.gov/government-works), without
  copyright in the USA. No key and no terms to accept. Every table names the source.
- Two parts of the files are not kept, because others may have rights in them: the text on what a drug is used for, which looks like that of a commercial drug database, and the codes and descriptions of
  procedures, some of which belong to the American Medical Association (CPT).
- Real rows are in the repository for tests (`infra/compose/fixtures/us_medicare.zip`), without these two parts and without columns that the pipeline does not read.
- No new dependency: `openlakehouse-medicare` uses `openlakehouse-api` and `httpx`, already in use.


### US small business loans (2026-12-27, ADR-0172)
- [7(a) & 504 FOIA](https://data.sba.gov/) of the US Small Business Administration: the catalogue gives the licence as [public domain](https://www.usa.gov/publicdomain/label/1.0/). No key. Every table names
  the source.
- The files name the borrowers, many of them single persons. These columns are left out when a file is read, so no table has them.
- Real rows of the US islands, Vermont and Delaware are in the repository for tests (`infra/compose/fixtures/us_business_loans.zip`), with the columns about the borrower emptied and nothing else changed.
- Not used: the register of legal entity identifiers (GLEIF). Its data is CC0, but using the download binds the user to terms with a contractual penalty, and only a person can agree to that.
- No new dependency: `openlakehouse-loans` uses `openlakehouse-api` and `httpx`, already in use.


### US flights (2026-12-27, ADR-0171)
- [Reporting carrier on-time performance](https://www.transtats.bts.gov/) of the US Bureau of Transportation Statistics, an office of the Department of Transportation: a work of the US government, without
  copyright (17 U.S.C. 105). No key. Every table names the source.
- Airports: [OurAirports](https://ourairports.com/data/), "released to the Public Domain", without a guarantee. Credit is not required, and `dim_airport` gives it.
- Real rows of five airports in two weeks are in the repository for tests (`infra/compose/fixtures/us_flights.zip`, unchanged).
- No new dependency: `openlakehouse-flights` uses `openlakehouse-api` and `httpx`, already in use.


### Hedge funds and funding markets (2026-12-26, ADR-0158)
- The [OFR Financial Stress Index](https://www.financialresearch.gov/financial-stress-index/) (`fsi.csv`) of the same office, under the same notice: loaded by `market_stress_medallion`, and its file of 2026-12-25 is in the test fixtures unchanged (ADR-0259).
- Series of the [Hedge Fund Monitor](https://www.financialresearch.gov/hedge-fund-monitor/) and the [Short-term Funding Monitor](https://www.financialresearch.gov/short-term-funding-monitor/)
  of the US Office of Financial Research, an office of the Treasury: works of the US government [without copyright; credit is requested](https://www.financialresearch.gov/legal-notices/), and every
  table names the source. No key. The series are in the repository for tests (`infra/compose/fixtures/ofr_funding.zip`, unchanged, repo since July 2025).
- Not loaded: its copies of rates of the New York Fed, whose own terms a person has to accept.
- No new dependency: `openlakehouse-funding` uses `openlakehouse-api` and `httpx`, already in use.

### Complaints about banks and lenders (2026-12-26, ADR-0156)
- The [consumer complaint database](https://www.consumerfinance.gov/data-research/consumer-complaints/) of the US Consumer Financial Protection Bureau: its service names CC0 as the licence in
  each answer. No key. The numbers of 2024 and 2025 are in the repository for tests (`infra/compose/fixtures/cfpb_complaints.zip`, unchanged, without what people wrote).
- The people of each state on 1 July 2025: [US Census Bureau](https://www2.census.gov/programs-surveys/popest/datasets/2020-2025/state/totals/), a work of the US government.
- No new dependency: `openlakehouse-complaints` uses `openlakehouse-api` and `httpx`, already in use.
### Trading activity and fund holdings (2026-12-26, ADR-0154, ADR-0155)
- [Metrics by individual security](https://www.sec.gov/data-research/sec-markets-data/marketstructuredata-security) and the
  [Form 13F data sets](https://www.sec.gov/data-research/sec-markets-data/form-13f-data-sets) of the US Securities and Exchange Commission: works of the US government. The SEC wants a
  contact with each request, which each installation gives itself.
- The numbers of securities in the reports (CUSIP) belong to CUSIP Global Services. An installation loads them from the SEC for itself. None are in this repository.
- The [insider transactions data sets](https://www.sec.gov/data-research/sec-markets-data/insider-transactions-data-sets) (2026-12-27, ADR-0195) are works of the US government too. They
  have the addresses of people, which are never stored, and are not in this repository.
- The [Form D data sets](https://www.sec.gov/data-research/sec-markets-data/form-d-data-sets) (2026-12-27, ADR-0196) are works of the US government. The tables of the people named in
  them are never read, and the rows recorded for tests have companies and funds only.
- No new dependency: all are part of `openlakehouse-filings`.

### US government contracts (2026-12-26, ADR-0153)
- Sums of contracts from [USAspending.gov](https://www.usaspending.gov), the site of the US Department of the Treasury that the DATA Act requires: works of the US government. No key.
- Dun & Bradstreet's numbers of companies (DUNS), and what is tied to them, are its property, with a [limited licence](https://www.fpds.gov/help/DnB.htm). The site still
  delivers them. The pipeline never stores them, and asks for companies only since fiscal year 2023, when names and numbers (UEI) come from the
  [government's own register](https://www.hud.gov/sites/dfiles/Housing/documents/TRACS_UEI_Notification.pdf).
- The sums of the fiscal years 2024 and 2025 are in the repository for tests (`infra/compose/fixtures/us_contracts.zip`, figures unchanged, without DUNS numbers).
- Grants (ADR-0166) come from the same site under the same rules. Grants to people have no name or number there ("REDACTED DUE TO PII") and are set aside. Two years are in `us_grants.zip`, without DUNS
  numbers.
- No new dependency: `openlakehouse-contracts` uses `openlakehouse-api` and `httpx`, already in use.

### Foreign holders of US securities (2026-12-26, ADR-0146)
- The Treasury International Capital data of the US Department of the Treasury, a work of the US government,
  [listed under CC0](https://catalog.data.gov/dataset/treasury-international-capital-tic-u-s-transactions-with-foreign-residents-in-longterm-sec/resource/e89c7fd9-139a-4c41-a503-2a712d1b6d98)
  in its catalogue. No key. The rows since August 2025 are in the repository for tests (`infra/compose/fixtures/treasury_holdings.zip`, edition of December 2026, values unchanged).
- No new dependency: `openlakehouse-holdings` uses `openlakehouse-api` and `httpx`, already in use.

### US house prices (2026-12-26, ADR-0143)
- The house price indexes of the Federal Housing Finance Agency, a work of the US government, [listed under CC0](https://catalog.data.gov/search?q=fhfa+house+price+index) in its
  catalogue. No key. "FHFA HPI" is a [trademark](https://www.fhfa.gov/faqs/hpi), so we name the agency only as the source. The rows of ten states and eight cities since 1995 and
  of the country since 1975 are in the repository for tests (`infra/compose/fixtures/fhfa_house_prices.zip`, edition of December 2026, values unchanged).
- No new dependency: `openlakehouse-housing` uses `openlakehouse-api` and `httpx`, already in use.

### Central banks (2026-12-26, ADR-0137)
- Policy rates, consumer prices, house prices (ADR-0144), exchange rates (ADR-0164) and credit (ADR-0168) of the Bank for International Settlements under its [terms of permitted use](https://data.bis.org/help/legal): unrestricted when the BIS is
  named, nothing suggests its endorsement, and a paid product does not cost more because of them. The rows of twelve countries since 2015 are in the repository for tests
  (`infra/compose/fixtures/bis_statistics.zip`, edition of December 22, 2026, values unchanged).
- No new dependency: `openlakehouse-centralbanks` uses `openlakehouse-api` and `httpx`, already in use.

### Electricity of the world (2026-12-26, ADR-0135)
- Ember's yearly and monthly electricity data under [CC BY 4.0](https://ember-energy.org/creative-commons/): free for any use when Ember is named and changes are said. The
  table comments and the dashboard do both. The rows of ten countries and groups, years since 2015 and months since 2023, are in the repository for tests
  (`infra/compose/fixtures/ember_electricity.zip`, editions of December 1 and December 21, 2026, values unchanged).
- No new dependency: `openlakehouse-electricity` uses `openlakehouse-api` and `httpx`, already in use.

### Maps (2026-12-26, ADR-0133)
- `world-atlas` 2.0.2 (ISC): shapes of [Natural Earth](https://www.naturalearthdata.com/about/terms-of-use/), in the public domain. `i18n-iso-countries` 7.14.0 (MIT) with
  `diacritics` 1.3.0 (MIT): only its table of ISO codes is used.
- `us-atlas` 3.0.1 (ISC, ADR-0142): shapes of the states from the Census Bureau's [cartographic boundary files](https://www.census.gov/geographies/mapping-files/time-series/geo/cartographic-boundary.html),
  works of the US government in the public domain. `apps/web/src/lib/newCounties.json` has 11 newer counties from the same source (ADR-0192).

### European economies (2026-12-26, ADR-0132)
- Eurostat, tables `prc_hicp_minr`, `une_rt_m`, `irt_lt_mcby_m` and `sts_inpr_m`. [Eurostat's terms](https://ec.europa.eu/eurostat/help/copyright-notice): free for commercial
  and other use when the source is named and changes are stated, but not the data of countries outside the EU, EFTA and the candidates. The pipeline leaves those out, and the
  table comments name the source and say what is calculated. The months since January 2023 are in the repository for tests (`infra/compose/fixtures/eurostat_europe.zip`,
  values unchanged, without those countries).
- No new dependency: `openlakehouse-europe` uses `openlakehouse-api` and `httpx`, already in use.

### US national debt (2026-12-26, ADR-0127)
- Debt to the Penny, Monthly Statement of the Public Debt, Average Interest Rates on US Treasury Securities and Interest Expense on the Public Debt Outstanding (ADR-0131), Monthly Treasury Statement and Daily Treasury Statement (ADR-0150), US Department of the Treasury. The pipeline downloads them;
  the rows since 2024 are in the repository for tests (`infra/compose/fixtures/us_debt.zip`, values unchanged). Work of the US government has no copyright in the United
  States ([17 USC 105](https://www.law.cornell.edu/uscode/text/17/105)). The table comments name the source.
- Auctions of Treasury securities (ADR-0147) from Fiscal Data and from TreasuryDirect, both services of the same department, under the same rule.
- No new dependency: `openlakehouse-debt` uses `openlakehouse-api` and `httpx`, already in use.

### Interest rates (2026-12-26, ADR-0123)
- Daily par yield curve rates and par real yield curve rates, US Department of the Treasury. The pipeline downloads them; the files of 2024 to 2026 are in the
  repository for tests (`infra/compose/fixtures/treasury_rates.zip`, values unchanged).
- Work of the US government has no copyright in the United States ([17 USC 105](https://www.law.cornell.edu/uscode/text/17/105)). The table comments name the source.
- Euro area yield curves, European Central Bank ([free reuse](https://www.ecb.europa.eu/services/using-our-site/disclaimer/html/index.en.html) with the source named and
  changes said, ADR-0126). The rates of 2024 to 2026 are in the repository for tests (`infra/compose/fixtures/ecb_yields.zip`, three of the columns, values unchanged).
  The table comments name the source and say that the rates are rounded.
- No new dependency: `openlakehouse-yields` uses `openlakehouse-api` and `httpx`, already in use.

### Farm goods (2026-12-26, ADR-0122)
- Production, Supply and Distribution, US Department of Agriculture, Foreign Agricultural Service. The pipeline downloads it; the balances of five goods in eight
  countries since 2018 are in the repository for tests (`infra/compose/fixtures/usda_psd.zip`, a part of the edition of December 2026, values unchanged).
- Work of the US government has no copyright in the United States ([17 USC 105](https://www.law.cornell.edu/uscode/text/17/105)). The table comments name the source.
- No new dependency: `openlakehouse-agriculture` uses `openlakehouse-api` and `httpx`, already in use.

### Commodity prices (2026-12-26, ADR-0121)
- Commodity Price Data (The Pink Sheet), World Bank. The pipeline downloads it; the prices of eight commodities since 2008 are in the repository for tests
  (`infra/compose/fixtures/world_bank_prices.xlsx`, a part of the edition of December 2, 2026, values unchanged).
- The [page of the data](https://www.worldbank.org/en/research/commodity-markets) links to the World Bank's terms for datasets and to
  [CC BY 4.0](https://datacatalog.worldbank.org/public-licenses#cc-by) as its licence. It allows any use when the source is named, which the tables do. We could not open the
  entry in the World Bank's catalog from here.
- New dependency: `openpyxl` 3.1.5 (MIT) with `et-xmlfile` 2.0.0 (MIT). `openlakehouse-commodities` also uses `openlakehouse-api` and `httpx`, already in use.

### Futures positions (2026-12-26, ADR-0120)
- Commitments of Traders, US Commodity Futures Trading Commission. The pipeline downloads them; 416 rows are in the repository for tests
  (`infra/compose/fixtures/cftc_positions.csv`, values unchanged).
- Work of the US government has [no copyright in the United States](https://www.law.cornell.edu/uscode/text/17/105), and
  [Data.gov](https://catalog.data.gov/dataset/commitments-of-traders) lists the data as public. We found no page of the CFTC that names a licence. The tables name the source.
- `openlakehouse-positions` depends on `openlakehouse-api` and `httpx`, both already in use.

### Crypto futures (2026-12-26, ADR-0118)
- Hyperliquid's public market data. We found no licence to copy it to others in its [documentation](https://hyperliquid.gitbook.io/hyperliquid-docs/historical-data). So
  **none of it is in the repository**: `infra/compose/fixtures/hyperliquid_example.json` is written by hand in the same format. Each installation loads its own.
- `openlakehouse-crypto` depends on `openlakehouse-api` and `httpx`, both already in use.

### Company filings (2026-12-26, ADR-0117)
- EDGAR, US Securities and Exchange Commission. The pipeline downloads the figures; those of 13 companies, and the list of their filings (ADR-0148), are in the repository for tests
  (`infra/compose/fixtures/sec_filings.json`).
- The SEC says that public filing content is [free to access and reuse](https://www.sec.gov/about/webmaster-frequently-asked-questions). It asks programs for a user
  agent with a name and an e-mail address, and for at most 10 requests a second. The pipeline waits 0.2 seconds after each request.
- `openlakehouse-filings` depends on `openlakehouse-api` and `httpx`, both already in use.

### Weather data (2026-12-26, ADR-0115)
- GHCN-Daily, NOAA National Centers for Environmental Information. The pipeline downloads it; 160 rows are in the repository for tests
  (`infra/compose/fixtures/noaa_daily.csv`).
- Only stations of the US government are accepted (`USW…`, `USC…`). Works of the US government are in the public domain. NOAA's entry in the
  [Registry of Open Data](https://registry.opendata.aws/noaa-ghcn/) gives the data under CC0-1.0 and asks to be named as the source, which the tables do.
- Not accepted: stations of other countries, for which [older notices](https://iridl.ldeo.columbia.edu/SOURCES/.NOAA/.NCDC/.GDCN/.agreement.html) limit
  commercial use (WMO Resolution 40), and volunteers' stations (`US1…`).
- `openlakehouse-weather` depends on `openlakehouse-api` and `httpx`, both already in use.

### Domain packages (2026-10-20, ADR-0023)
- `openlakehouse-numerai` (`domains/numerai`, Apache-2.0 like the rest of the core) adds no third-party dependency.
  Its only dependencies are the workspace package `openlakehouse-api` and `httpx`, both already in use.
- **Numerai's data is not in the repository.** [Its terms](https://numer.ai/terms) do not allow passing it on. Each installation downloads its own copy when somebody starts
  the pipeline (ADR-0119). `infra/compose/fixtures/numerai_example.json` has 16 rows that were written by hand in the same format.
- `numerapi` (the public Numerai client, MIT) is **not** added.


### Governance and operations (2026-11-20, ADR-0024)
- **No new Python or JavaScript dependency.** The M6 commits add an entry point (`platform_backup`) and use `cryptography`
  (Apache-2.0 OR BSD-3-Clause), already pinned before M6, for AES-256-GCM archive encryption. `uv.lock` and the web
  lockfile are unchanged.
- **PostgreSQL client tools (new, image-level).** `pg_dump` 17.11 is copied from the pinned `postgres:17.11-bookworm`
  image into the API image (`apps/api/Dockerfile`, stage `pgclient`). It is licensed under the PostgreSQL License
  (permissive, no copyleft). The shared libraries it links that are not in the glibc base (libpq and its transitive
  libraries, such as the LDAP, GSSAPI and Kerberos libraries) are copied with it. Their licences are permissive
  (PostgreSQL, OpenLDAP, MIT and Heimdal-style); the set is re-checked by the SBOM scan (see `docs/operations.md`).
- **Local CA and TLS.** The CA is generated with `cryptography` inside the API image; nginx (already present) serves the
  certificate. No new service image.
- **Not added:** no backup or encryption SaaS, no external CA, no new container image other than the pinned PostgreSQL
  build stage.

### Vulnerability scanning (2026-12-14, ADR-0037)
- **Scanners (not shipped in any image).** `pip-audit` 2.10.1 (Apache-2.0, run with uvx) and Grype 0.121.1
  (Apache-2.0, release binary checked against a pinned SHA-256).
- **New transitive dependency.** `python-multipart` 0.0.34 (Apache-2.0) in the MLflow server image, required by
  MLflow 3.18.1.

### Package round (2026-12-26, 1.17.0)
- **New transitive dependency.** `meteorjson` 3.13.0 (MPL-2.0 AND (Apache-2.0 OR MIT), Trail of Bits), required by dlt 1.34 in place of `orjson`.
- React Flow 13 adds `react-compiler-runtime` 1.0.0 (MIT) to the web app. The other new npm packages are for tests only (all MIT).

### Tracing (2026-12-14, ADR-0038)
- OpenTelemetry Python SDK, OTLP/HTTP exporter and the FastAPI/httpx/requests instrumentations (Apache-2.0), with
  `wrapt` (BSD-2-Clause). Jaeger 2.23.0 (`jaegertracing/jaeger`, Apache-2.0) as an opt-in image. Grafana Tempo was
  not chosen: AGPL-3.0.

## Assistant models (ADR-0030)
The workspace assistant does not bundle model weights. `./olh assistant enable` pulls Ollama (MIT, image
`ollama/ollama:0.40.24`) and, at the operator's request, a model from the Ollama registry. The tier models
(ADR-0044: `bonsai-2:9b`, `inkling-2-mini:26b-a5b`, `qwen4:35b-a3b`) and the embedding model `qwen3-embedding:0.6b`
(ADR-0049) are Apache-2.0. Opt-in free cloud fallbacks
serve open-weight models (`docs/ai-models.md`); their terms of service are the operator's to accept. Operators who choose another model accept its licence; some popular weights
(for example Llama community licences) carry use restrictions.
