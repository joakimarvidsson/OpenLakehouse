"""Unit tests never touch real services; provide the settings the control plane requires."""

import os

os.environ.setdefault("OLH_JWT_SECRET", "unit-test-secret-unit-test-secret-0123456789")
os.environ.setdefault("OLH_POLARIS_ROOT_ID", "x")
os.environ.setdefault("OLH_POLARIS_ROOT_SECRET", "x")
os.environ.setdefault("OLH_S3_ROOT_USER", "x")
os.environ.setdefault("OLH_S3_ROOT_PASSWORD", "x")
