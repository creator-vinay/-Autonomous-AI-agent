"""Module 1 verification tests: environment, packages, and secret handling.

Run from the project root (with .venv activated):
    pytest -v
"""

import importlib
import sys
from importlib.metadata import version
from pathlib import Path

import pytest
from dotenv import dotenv_values

PROJECT_ROOT = Path(__file__).resolve().parent.parent

# (import name used in code, package name on PyPI)
REQUIRED_PACKAGES = [
    ("google.genai", "google-genai"),
    ("ddgs", "ddgs"),
    ("pydantic", "pydantic"),
    ("streamlit", "streamlit"),
    ("dotenv", "python-dotenv"),
    ("pytest", "pytest"),
]


# ---------- 1. Python environment ----------

def test_python_version_is_supported():
    assert sys.version_info >= (3, 11), f"Python 3.11+ required, found {sys.version}"


def test_running_inside_virtual_environment():
    # Inside a venv, sys.prefix points to .venv while sys.base_prefix points to the system Python.
    assert sys.prefix != sys.base_prefix, (
        "Not inside a virtual environment. Run: source .venv/bin/activate"
    )


# ---------- 2. Packages ----------

@pytest.mark.parametrize("import_name, pypi_name", REQUIRED_PACKAGES)
def test_required_package_imports(import_name, pypi_name):
    importlib.import_module(import_name)  # raises ImportError if missing


def test_key_classes_are_available():
    # These are the exact entry points later modules will use.
    from google import genai
    from ddgs import DDGS
    from pydantic import BaseModel

    assert hasattr(genai, "Client")
    assert callable(DDGS)
    assert BaseModel is not None


def test_installed_versions_match_requirements():
    pinned = {}
    for line in (PROJECT_ROOT / "requirements.txt").read_text().splitlines():
        line = line.split("#")[0].strip()
        if "==" in line:
            name, ver = line.split("==")
            pinned[name.strip()] = ver.strip()

    assert pinned, "requirements.txt has no pinned packages"
    mismatches = {name: (ver, version(name)) for name, ver in pinned.items() if version(name) != ver}
    assert not mismatches, f"(expected, installed) mismatches: {mismatches}"


def test_agent_package_is_importable():
    import agent  # noqa: F401


# ---------- 3. Secret handling ----------

def test_env_file_is_git_ignored():
    ignored = (PROJECT_ROOT / ".gitignore").read_text().splitlines()
    assert ".env" in [line.strip() for line in ignored]


def test_env_example_has_no_real_secret():
    values = dotenv_values(PROJECT_ROOT / ".env.example")
    assert "GEMINI_API_KEY" in values
    assert values["GEMINI_API_KEY"] == "your_api_key_here"


def test_dotenv_reads_values_correctly(tmp_path):
    # Uses a temporary fake file, so the real .env is never read here.
    fake_env = tmp_path / ".env"
    fake_env.write_text("GEMINI_API_KEY=fake-test-key\n")
    assert dotenv_values(fake_env)["GEMINI_API_KEY"] == "fake-test-key"
