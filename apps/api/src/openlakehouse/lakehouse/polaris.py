"""Apache Polaris management-API client and idempotent platform bootstrap.

Security model (enforced by Polaris, not by the UI):

* The Polaris *root* principal is used only here, for bootstrap and credential rotation.
* ``olh_writer`` principal → principal role ``olh_writers`` → catalog role ``lakehouse_writer``
  (CATALOG_MANAGE_CONTENT). Used for platform roles ``engineer`` and ``admin`` and for pipelines.
* ``olh_reader`` principal → principal role ``olh_readers`` → catalog role ``lakehouse_reader``
  (list/read metadata + TABLE_READ_DATA only). Used for ``analyst`` and ``viewer``.

Interactive access (Data Explorer, SQL editor, MCP) uses one Polaris principal per platform user or service
account instead (``olh_u_<id>``, ADR-0035, ``lakehouse.principals``) in the same principal roles, with a
session scoped to the one role that matches the caller's effective platform role.

Engines (DuckDB, PyIceberg) authenticate to Polaris with one of these principals; Trino and Spark
(full profile) have their own principals in the same principal roles (``lakehouse.engines``). So a
read-only user cannot commit to a table even through raw SQL, whatever the engine. Data files are
accessed with short-lived credentials vended by Polaris for the table location.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass

import httpx
from pyarrow import fs as pafs
from sqlalchemy import select

from ..config import Settings, get_settings
from ..db import ServiceCredential, session_scope, utcnow
from ..security import decrypt_secret, encrypt_secret

log = logging.getLogger(__name__)

WRITER = "olh_writer"
READER = "olh_reader"
WRITERS_ROLE = "olh_writers"
READERS_ROLE = "olh_readers"

READER_CATALOG_ROLE = "lakehouse_reader"
# Always on the whole catalog: readers see the names of all schemas.
READER_PRIVILEGES = ["CATALOG_READ_PROPERTIES", "NAMESPACE_LIST", "NAMESPACE_READ_PROPERTIES"]
# On the whole catalog, or on each schema that is not restricted (ADR-0086, ``lakehouse.restricted``).
READER_DATA_PRIVILEGES = [
    "TABLE_LIST",
    "TABLE_READ_PROPERTIES",
    "TABLE_READ_DATA",
    "VIEW_LIST",
    "VIEW_READ_PROPERTIES",
]
WRITER_PRIVILEGES = ["CATALOG_MANAGE_CONTENT"]


SHARE_PREFIX = "olh_schema_"


def share_role(schema: str) -> str:
    """The principal role, and in each catalog the catalog role, of those a restricted schema is shared with."""
    return f"{SHARE_PREFIX}{schema}"


@dataclass(frozen=True)
class ClientCredential:
    client_id: str
    client_secret: str

    @property
    def credential(self) -> str:
        return f"{self.client_id}:{self.client_secret}"


class PolarisAdmin:
    def __init__(self, settings: Settings | None = None) -> None:
        self.s = settings or get_settings()
        self._token: str | None = None
        self._token_exp = 0.0
        self.http = httpx.Client(base_url=self.s.polaris_url, timeout=30.0)

    # --- auth -----------------------------------------------------------------------------
    def _headers(self) -> dict[str, str]:
        if not self._token or time.time() > self._token_exp - 60:
            r = self.http.post(
                "/api/catalog/v1/oauth/tokens",
                data={"grant_type": "client_credentials", "scope": "PRINCIPAL_ROLE:ALL"},
                auth=(self.s.polaris_root_id, self.s.polaris_root_secret.get_secret_value()),
                headers={"Polaris-Realm": self.s.polaris_realm},
            )
            r.raise_for_status()
            body = r.json()
            self._token = body["access_token"]
            self._token_exp = time.time() + int(body.get("expires_in", 3600))
        return {"Authorization": f"Bearer {self._token}", "Polaris-Realm": self.s.polaris_realm}

    def _req(self, method: str, path: str, ok: tuple[int, ...] = (200, 201, 204), **kw) -> httpx.Response:
        r = self.http.request(method, f"/api/management/v1{path}", headers=self._headers(), **kw)
        if r.status_code not in ok:
            raise RuntimeError(f"Polaris {method} {path} -> {r.status_code}: {r.text[:500]}")
        return r

    # --- primitives -----------------------------------------------------------------------
    def get_catalog(self, name: str) -> dict | None:
        r = self._req("GET", f"/catalogs/{name}", ok=(200, 404))
        return r.json() if r.status_code == 200 else None

    def create_catalog(self, name: str, location: str) -> None:
        s = self.s
        self._req(
            "POST",
            "/catalogs",
            ok=(201, 409),
            json={
                "catalog": {
                    "name": name,
                    "type": "INTERNAL",
                    "readOnly": False,
                    "properties": {"default-base-location": location},
                    "storageConfigInfo": {
                        "storageType": "S3",
                        "allowedLocations": [location],
                        "endpoint": s.s3_endpoint,
                        "endpointInternal": s.s3_endpoint,
                        "pathStyleAccess": True,
                        "region": s.s3_region,
                    },
                }
            },
        )

    def ensure_principal(self, name: str) -> ClientCredential | None:
        """Create a principal; returns credentials only when newly created."""
        r = self._req("POST", "/principals", ok=(201, 409), json={"principal": {"name": name}})
        if r.status_code == 409:
            return None
        c = r.json()["credentials"]
        return ClientCredential(c["clientId"], c["clientSecret"])

    def principal_client_ids(self) -> dict[str, str]:
        """The client id of each principal, by name."""
        return {p["name"]: p.get("clientId", "") for p in self._req("GET", "/principals").json().get("principals", [])}

    def rotate_principal(self, name: str) -> ClientCredential:
        r = self._req("POST", f"/principals/{name}/rotate")
        c = r.json()["credentials"]
        return ClientCredential(c["clientId"], c["clientSecret"])

    def ensure_principal_role(self, name: str) -> None:
        self._req("POST", "/principal-roles", ok=(201, 409), json={"principalRole": {"name": name}})

    def list_principal_roles(self) -> list[str]:
        return [r["name"] for r in self._req("GET", "/principal-roles").json().get("roles", [])]

    def delete_principal_role(self, name: str) -> None:
        self._req("DELETE", f"/principal-roles/{name}", ok=(204, 404))

    def delete_catalog_role(self, catalog: str, name: str) -> None:
        self._req("DELETE", f"/catalogs/{catalog}/catalog-roles/{name}", ok=(204, 404))

    def ensure_catalog_role(self, catalog: str, name: str) -> None:
        self._req("POST", f"/catalogs/{catalog}/catalog-roles", ok=(201, 409), json={"catalogRole": {"name": name}})

    def grant_catalog_privilege(self, catalog: str, role: str, privilege: str) -> None:
        self._req(
            "PUT",
            f"/catalogs/{catalog}/catalog-roles/{role}/grants",
            ok=(200, 201),
            json={"grant": {"type": "catalog", "privilege": privilege}},
        )

    def _grant(self, method: str, catalog: str, role: str, grant: dict) -> None:
        # Polaris revokes a grant with POST and answers 404 when it, or its schema, is gone.
        ok = (200, 201) if method == "PUT" else (200, 201, 204, 404)
        self._req(method, f"/catalogs/{catalog}/catalog-roles/{role}/grants", ok=ok, json={"grant": grant})

    def revoke_catalog_privilege(self, catalog: str, role: str, privilege: str) -> None:
        self._grant("POST", catalog, role, {"type": "catalog", "privilege": privilege})

    def grant_namespace_privilege(self, catalog: str, role: str, namespace: str, privilege: str) -> None:
        self._grant("PUT", catalog, role, {"type": "namespace", "namespace": [namespace], "privilege": privilege})

    def revoke_namespace_privilege(self, catalog: str, role: str, namespace: str, privilege: str) -> None:
        self._grant("POST", catalog, role, {"type": "namespace", "namespace": [namespace], "privilege": privilege})

    def assign_catalog_role(self, principal_role: str, catalog: str, catalog_role: str) -> None:
        self._req(
            "PUT",
            f"/principal-roles/{principal_role}/catalog-roles/{catalog}",
            ok=(200, 201),
            json={"catalogRole": {"name": catalog_role}},
        )

    def assign_principal_role(self, principal: str, principal_role: str) -> None:
        self._req(
            "PUT",
            f"/principals/{principal}/principal-roles",
            ok=(200, 201),
            json={"principalRole": {"name": principal_role}},
        )

    def revoke_principal_role(self, principal: str, principal_role: str) -> None:
        self._req("DELETE", f"/principals/{principal}/principal-roles/{principal_role}", ok=(204, 404))

    def delete_principal(self, name: str) -> None:
        self._req("DELETE", f"/principals/{name}", ok=(204, 404))

    def list_grants(self, catalog: str, role: str) -> list[dict]:
        return self._req("GET", f"/catalogs/{catalog}/catalog-roles/{role}/grants").json().get("grants", [])


def ensure_bucket(s: Settings) -> None:
    host = s.s3_endpoint.split("://", 1)[1]
    scheme = s.s3_endpoint.split("://", 1)[0]
    fs = pafs.S3FileSystem(
        access_key=s.s3_root_user,
        secret_key=s.s3_root_password.get_secret_value(),
        endpoint_override=host,
        scheme=scheme,
        region=s.s3_region,
        force_virtual_addressing=False,
        allow_bucket_creation=True,
    )
    info = fs.get_file_info(s.warehouse_bucket)
    if info.type == pafs.FileType.NotFound:
        fs.create_dir(s.warehouse_bucket)
        log.info("created bucket %s", s.warehouse_bucket)


def _store_credential(name: str, cred: ClientCredential, rotated: bool = False) -> None:
    with session_scope() as db:
        row = db.get(ServiceCredential, name)
        if row is None:
            row = ServiceCredential(name=name, client_id=cred.client_id, secret_encrypted="")
            db.add(row)
        row.client_id = cred.client_id
        row.secret_encrypted = encrypt_secret(cred.client_secret)
        if rotated:
            row.rotated_at = utcnow()
        db.commit()


def load_credential(name: str) -> ClientCredential:
    with session_scope() as db:
        row = db.scalar(select(ServiceCredential).where(ServiceCredential.name == name))
        if row is None:
            raise RuntimeError(f"service credential {name!r} missing; bootstrap has not completed")
        return ClientCredential(row.client_id, decrypt_secret(row.secret_encrypted))


def bootstrap_lakehouse(settings: Settings | None = None) -> None:
    """Idempotently create bucket, catalog, roles, grants and service principals."""
    s = settings or get_settings()
    ensure_bucket(s)
    admin = PolarisAdmin(s)
    # One Polaris catalog per environment (ADR-0034): prod is s.catalog, the others <catalog>_<env>.
    catalogs = [s.catalog_for(env) for env in s.environments]
    for env in s.environments:
        name, location = s.catalog_for(env), s.warehouse_location_for(env)
        if admin.get_catalog(name) is None:
            admin.create_catalog(name, location)
            log.info("created Polaris catalog %s at %s", name, location)

    for principal, prole, crole, privileges in (
        (WRITER, WRITERS_ROLE, "lakehouse_writer", WRITER_PRIVILEGES),
        (READER, READERS_ROLE, READER_CATALOG_ROLE, READER_PRIVILEGES),
    ):
        admin.ensure_principal_role(prole)
        for catalog in catalogs:
            admin.ensure_catalog_role(catalog, crole)
            for priv in privileges:
                admin.grant_catalog_privilege(catalog, crole, priv)
            admin.assign_catalog_role(prole, catalog, crole)
        cred = admin.ensure_principal(principal)
        if cred is not None:
            _store_credential(principal, cred)
        else:
            # Principal exists. If we lost its secret (e.g. fresh control-plane DB), rotate it.
            try:
                load_credential(principal)
            except RuntimeError:
                _store_credential(principal, admin.rotate_principal(principal), rotated=True)
        admin.assign_principal_role(principal, prole)

    # What readers may read: everything, except restricted schemas (ADR-0086).
    from . import restricted

    restricted.sync(admin, force=True)

    # Additional engines (full profile, ADR-0018): their own principals in the same principal roles.
    from .engines import ensure_engine_secrets

    ensure_engine_secrets(admin, s)


def rotate_service_credentials() -> list[str]:
    from .engines import ensure_engine_secrets

    admin = PolarisAdmin()
    rotated = []
    for principal in (WRITER, READER):
        _store_credential(principal, admin.rotate_principal(principal), rotated=True)
        rotated.append(principal)
    rotated += ensure_engine_secrets(admin, rotate=True)
    return rotated
