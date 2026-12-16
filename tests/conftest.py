"""Unit tests run the nodes against FakeShotgun: no site, no secrets, nothing written outside tmp dirs."""

from __future__ import annotations

import os
import tempfile
from collections.abc import Iterator

# Never let an engine import write the real user config.
os.environ["GTN_ENGINE_CONFIG_DIR"] = tempfile.mkdtemp(prefix="flow-nodes-gtn-config-")

from typing import Any  # noqa: E402

import pytest  # noqa: E402
from flow_tracking import base, client, schema  # noqa: E402

from tests.fake_shotgun import FakeShotgun  # noqa: E402

SECRETS = {
    "SHOTGRID_URL": "https://studio.shotgrid.test",
    "SHOTGRID_SCRIPT_NAME": "gtn",
    "SHOTGRID_API_KEY": "not-a-real-key",
}


@pytest.fixture
def secrets(monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    values = dict(SECRETS)
    monkeypatch.setattr(base, "SECRETS", lambda key: values.get(key, ""))
    return values


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch, tmp_path: Any, secrets: dict[str, str]) -> Iterator[FakeShotgun]:
    sg = FakeShotgun()
    client.clear()
    monkeypatch.setattr(client, "FACTORY", lambda url, script, key: sg)
    monkeypatch.setenv(schema.CACHE_ENV, str(tmp_path / "cache"))
    outputs = tmp_path / "outputs"
    monkeypatch.setattr(base, "OUTPUTS", lambda: outputs)
    yield sg
    client.clear()


@pytest.fixture
def handle(fake: FakeShotgun) -> dict[str, Any]:
    """A Session run on project Demo: the sg output every other node takes."""
    from flow_tracking.session import FlowSession

    session = FlowSession(name="Flow Session")
    session.set_parameter_value("project", "Demo")
    session.execute()
    return session.parameter_output_values["sg"]


def wired(node: Any, handle: dict[str, Any], **values: Any) -> Any:
    node.set_parameter_value("sg", handle)
    for name, value in values.items():
        node.set_parameter_value(name, value)
    return node


def out(node: Any, name: str) -> Any:
    return node.parameter_output_values.get(name)
