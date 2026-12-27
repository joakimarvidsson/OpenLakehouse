"""Settings: what a wrong one says."""

import traceback

import pytest
from openlakehouse.config import Settings
from pydantic import ValidationError

NAMES = ("POLARIS_ROOT_ID", "POLARIS_ROOT_SECRET", "S3_ROOT_USER", "S3_ROOT_PASSWORD", "JWT_SECRET", "DATABASE_URL")
VALUES = {f"OLH_{name}": f"value-of-{name}" for name in (*NAMES, "SEC_CONTACT")}


@pytest.mark.parametrize(
    ("name", "value"),
    [("OLH_JWT_SECRET", None), ("OLH_S3_ROOT_USER", None), ("OLH_ASSISTANT_TIMEOUT_S", "wrong-value")],
)
def test_a_wrong_setting_is_named_and_no_value_is_shown(monkeypatch, name, value):
    for k, v in VALUES.items():
        monkeypatch.setenv(k, v)
    Settings()  # they are right together
    if value is None:
        monkeypatch.delenv(name)
    else:
        monkeypatch.setenv(name, value)
    with pytest.raises(ValidationError) as e:
        Settings()
    shown = "".join(traceback.format_exception(e.value))
    assert name.removeprefix("OLH_").lower() in shown
    assert "input_value" not in shown
    for v in [*VALUES.values(), "wrong-value"]:
        assert v not in shown
