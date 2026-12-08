"""The committed Feature Definition Language files match what the server serves."""

from __future__ import annotations

from pathlib import Path

import pytest

from cubos_sila.fdl import definitions, filename


FDL_DIR = Path(__file__).resolve().parents[1] / "fdl"
LEGACY = {"CubStatus-v1.sila.xml", "ProtocolExecution-v1.sila.xml", "RunResults-v1.sila.xml"}


@pytest.fixture(scope="module")
def served():
    import asyncio

    return asyncio.run(definitions())


def test_committed_fdl_matches_served_definitions(served):
    committed = {path.name for path in FDL_DIR.glob("*.sila.xml")}
    assert committed == {filename(identifier) for identifier in served}
    assert LEGACY <= committed
    for identifier, content in served.items():
        assert (FDL_DIR / filename(identifier)).read_text(encoding="utf-8") == content.rstrip() + "\n", (
            f"{identifier} changed; regenerate with python -m cubos_sila.fdl services/sila/fdl and bump the "
            "feature version for any breaking change"
        )


def test_fdl_files_validate_against_the_sila_schema(served):
    xmlschema = pytest.importorskip("xmlschema")
    import sila

    schema = xmlschema.XMLSchema(str(Path(sila.__file__).parent / "resources" / "FeatureDefinition.xsd"))
    for path in sorted(FDL_DIR.glob("*.sila.xml")):
        schema.validate(str(path))
