# 0004. RustFS as the default S3 object store

- Status: Accepted (with a maturity-risk review at 2027-01)
- Date: 2026-10-11

## Context
Most open lakehouse stacks used MinIO. As of 2026 the MinIO community repo states "**THIS REPOSITORY IS NO LONGER MAINTAINED**". Its last release was 2025-10-15 and Docker Hub `minio/minio` has no tags, and it is AGPL-3.0 anyway. We need a permissively licensed, S3-compatible store that runs as a single node for Lite and can scale to a few nodes for Full. See [component-matrix §3](../research/component-matrix.md#3-object-storage-s3).

## Decision
**RustFS 1.0.1** (`rustfs/rustfs:1.0.1`, Apache-2.0, GA 1.0.0 on 2026-09-16) is the default store.
- Use path-style addressing, buckets `warehouse`, `mlflow` and `staging`, and the console only on the internal network.
- Keep all S3 access behind standard S3 configuration (endpoint, keys, path style) so the store can be swapped.
- The compatibility test suite (CI) covers DuckDB, Trino, Spark, pyiceberg and MLflow, exercising multipart upload, ranged GET, ListObjectsV2 and DeleteObjects against the chosen store.

## Consequences
- The license is clean (Apache-2.0). It is lightweight, and Polaris tests it upstream (`polaris-rustfs-testcontainer`, plus the official Compose guide).
- **Maturity risk:** 1.0 is weeks old, and the performance and adoption claims are self-reported. The 1.0.1 notes still list replication, heal and S3 edge-case fixes. Mitigations:
  1. Pin exact versions.
  2. Run the compatibility suite before each version bump.
  3. Document a backup and restore path (`rclone`/`aws s3 sync`).
  4. Keep **SeaweedFS** as a tested alternative profile.
- STS/AssumeRole support for Polaris credential vending is **unverified**. Until a spike confirms it, engines use static scoped keys.

## Alternatives
- **SeaweedFS** 4.48 (Apache-2.0): mature and active, with its own Iceberg catalog. More components to run. **Fallback.**
- **Garage** v2.4.1: small and robust, but AGPL-3.0 with a narrower S3 surface. Users may plug it in themselves; we do not ship it.
- **MinIO**: unmaintained community edition and AGPL. **Rejected.**
- **Ceph RGW**: too heavy for a single node.
