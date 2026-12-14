"""Shared dotenv configuration for backend and Compose."""

import runpy
import shutil
from pathlib import Path

import pytest


@pytest.fixture
def project(tmp_path, monkeypatch):
    root = tmp_path / "project"
    config = root / "backend/app/core/config.py"
    config.parent.mkdir(parents=True)
    source_root = Path(__file__).resolve().parents[2]
    shutil.copyfile(source_root / "backend/app/core/config.py", config)
    for key in ("DATABASE_URL", "SECRET_KEY"):
        monkeypatch.delenv(key, raising=False)
    return root, runpy.run_path(str(config))["Settings"]


@pytest.mark.parametrize("working_directory", [".", "backend", "elsewhere"])
def test_backend_loads_shared_file_independent_of_working_directory(project, monkeypatch, working_directory):
    root, settings_type = project
    (root / ".env").write_text(
        "DATABASE_URL=postgresql+asyncpg://localhost/shared\n"
        "SECRET_KEY=shared-secret\nPOSTGRES_PASSWORD=compose-only\nWEB_PORT=8080\n"
    )
    (root / "backend/.env").write_text("DATABASE_URL=postgresql+asyncpg://localhost/obsolete\n")
    directory = root / working_directory
    directory.mkdir(exist_ok=True)
    monkeypatch.chdir(directory)

    settings = settings_type()

    assert settings.database_url == "postgresql+asyncpg://localhost/shared"
    assert settings.secret_key == "shared-secret"


def test_backend_environment_overrides_shared_file(project, monkeypatch):
    root, settings_type = project
    (root / ".env").write_text("DATABASE_URL=postgresql+asyncpg://localhost/development\n")
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://localhost/isolated_test")

    assert settings_type().database_url == "postgresql+asyncpg://localhost/isolated_test"


def test_backend_explicit_test_file_overrides_default_file(project):
    root, settings_type = project
    (root / ".env").write_text("DATABASE_URL=postgresql+asyncpg://localhost/development\n")
    test_file = root / "test.env"
    test_file.write_text("DATABASE_URL=postgresql+asyncpg://localhost/isolated_test\n")

    assert settings_type(_env_file=test_file).database_url == "postgresql+asyncpg://localhost/isolated_test"


def test_container_uses_injected_environment_without_dotenv(project, monkeypatch):
    _, settings_type = project
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://db/container")

    assert settings_type().database_url == "postgresql+asyncpg://db/container"
