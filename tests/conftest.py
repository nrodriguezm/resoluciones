import pytest

from pipeline.config import settings


@pytest.fixture(autouse=True)
def _no_supplier_register(tmp_path, monkeypatch):
    """A checkout can have a real data/ruts.csv: no test may read it."""
    monkeypatch.setattr(settings, "RUT_REGISTER_PATH", tmp_path / "no-register.csv")
