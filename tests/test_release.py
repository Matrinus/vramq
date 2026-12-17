"""Z8: version, Dockerfile, release workflow, changelog and formula agree."""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

import vramq

ROOT = Path(__file__).resolve().parents[1]
PYPROJECT = ROOT / "pyproject.toml"
CHANGELOG = ROOT / "CHANGELOG.md"
README = ROOT / "README.md"
DOCKERFILE = ROOT / "Dockerfile"
WORKFLOW = ROOT / ".github" / "workflows" / "release.yml"
FORMULA = ROOT / "packaging" / "homebrew" / "vramq.rb"


def _project_version() -> str:
    return str(tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))["project"]["version"])


def _changelog_sections() -> list[str]:
    return re.findall(r"^## \[([^\]]+)\]", CHANGELOG.read_text(encoding="utf-8"), re.MULTILINE)


def test_1_versions_agree_and_the_workflow_checks_the_tag() -> None:
    version = _project_version()
    assert version == vramq.__version__
    assert _changelog_sections()[0] == version
    assert f'assert_match "vramq {version}"' in FORMULA.read_text(encoding="utf-8")

    workflow = WORKFLOW.read_text(encoding="utf-8")
    assert 'tags: ["v*"]' in workflow
    # pyproject == __init__ == tag, checked before anything is built.
    assert '"project"' in workflow and '"version"' in workflow
    assert "__version__" in workflow or "__init__.py" in workflow
    assert 'tag="${GITHUB_REF_NAME#v}"' in workflow
    assert 'test "$pyproject" = "$tag"' in workflow


def test_2_changelog_documents_the_first_release() -> None:
    text = CHANGELOG.read_text(encoding="utf-8")
    assert "## [0.1.0] - 2026-12-07" in text
    section = text.split("## [0.1.0]", 1)[1].split("\n## [", 1)[0]
    assert "### Added" in section
    for feature in (
        "`run`",
        "`status`",
        "`queue`",
        "`cancel",
        "`doctor`",
        "Admission",
        "State",
        "Providers",
    ):
        assert feature in section, feature


def test_3_dockerfile_is_cpu_only_and_uses_a_state_volume() -> None:
    text = DOCKERFILE.read_text(encoding="utf-8")
    assert text.startswith("#") or "FROM python:3.12-slim" in text
    assert "FROM python:3.12-slim" in text
    assert "[gpu]" not in text, "the image must not install NVML"
    assert "COPY src" in text
    assert "pip install" in text
    assert "ENV PYTHONDONTWRITEBYTECODE=1" in text
    assert "VRAMQ_HOME=/state" in text
    assert "VOLUME /state" in text
    assert 'ENTRYPOINT ["vramq"]' in text


def test_4_workflow_builds_checks_and_releases() -> None:
    text = WORKFLOW.read_text(encoding="utf-8")
    assert "python -m build" in text
    assert "twine check dist/*" in text
    assert "actions/upload-artifact" in text
    assert "softprops/action-gh-release" in text
    assert "CHANGELOG.md" in text
    assert "contents: write" in text


def test_5_publishing_to_pypi_uses_oidc_only() -> None:
    text = WORKFLOW.read_text(encoding="utf-8")
    assert "pypa/gh-action-pypi-publish" in text
    assert "environment: pypi" in text
    assert "id-token: write" in text
    assert "TODO(pypi)" not in text
    for line in text.splitlines():
        if "pypa/gh-action-pypi-publish" in line or "environment: pypi" in line:
            assert not line.lstrip().startswith("#"), line
    assert "password" not in text.lower(), "PyPI publication must not use a stored token"


def test_6_readme_has_an_honest_docker_section() -> None:
    text = README.read_text(encoding="utf-8")
    section = text.split("## Docker", 1)[1].split("\n## ", 1)[0]
    assert (
        "docker run --rm -e VRAMQ_FAKE_GPU=16000,16000 -v vramq-state:/state vramq status"
        in section
    )
    assert "does not see" in section and "GPU" in section
    assert "volume" in section
    assert "demonstration" in section


def test_7_formula_skeleton_has_a_hash_of_a_real_sdist() -> None:
    text = FORMULA.read_text(encoding="utf-8")
    assert re.search(r"^class Vramq < Formula$", text, re.MULTILINE)
    assert 'url "https://github.com/Matrinus/vramq/releases/download/v0.2.0/' in text
    assert 'license "MIT"' in text
    assert re.search(r'^\s*sha256 "[0-9a-f]{64}"$', text, re.MULTILINE)
    assert "Skeleton" in text and "not audited" in text


def test_8_readme_status_matches_the_package_and_names_pypi() -> None:
    text = README.read_text(encoding="utf-8")
    assert f"**Status: v{vramq.__version__}**" in text
    assert "pre-release" not in text
    assert "TODO(pypi)" not in text
