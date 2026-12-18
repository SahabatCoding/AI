import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "data"), str(ROOT / "src"), str(ROOT / "tests")]

import dictionary  # noqa: E402
import seed  # noqa: E402


@pytest.fixture(scope="session")
def db_path(tmp_path_factory):
    path = tmp_path_factory.mktemp("db") / "uji.db"
    seed.build(path)
    return path


@pytest.fixture(scope="session", autouse=True)
def kamus_sementara(tmp_path_factory):
    """Kamus bisnis tes ditulis ke folder sementara, bukan data/kamus.db."""
    dictionary.PATH_OVERRIDE = tmp_path_factory.mktemp("kamus") / "kamus.db"
    yield
    dictionary.PATH_OVERRIDE = None
