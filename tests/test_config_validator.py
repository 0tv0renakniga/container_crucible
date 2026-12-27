from __future__ import annotations

import json
from pathlib import Path

import pytest

from forge.config import (
    ValidationResult,
    default_config,
    default_enable_crb,
    load_base_images,
    load_config,
    load_config_file,
    load_env_template,
    load_packages_data,
    load_source_recipes,
    validate_config,
)


class TestBundledDataAndLoader:
    def test_bundled_data_loads_expected_keys(self) -> None:
        pkgs = load_packages_data()
        for key in (
            "baseline",
            "blocked",
            "command_to_pkg",
            "pip_tools",
            "macro_to_pkg",
            "lib_keywords",
            "module_to_pip",
        ):
            assert key in pkgs
        assert "gcc" in pkgs["baseline"]
        assert "coreutils" in pkgs["blocked"]

        recipes = load_source_recipes()
        assert "gsl-devel" in recipes
        assert "hdf5-devel" in recipes

        env_tpl = load_env_template()
        assert "LD_LIBRARY_PATH" in env_tpl
        assert "MPLBACKEND" in env_tpl

        base_imgs = load_base_images()
        assert base_imgs["default_base"]
        assert "ubi-8-codeready-builder" in default_enable_crb()

    def test_default_config_returns_isolated_copies(self) -> None:
        c1 = default_config()
        c2 = default_config()
        c1["packages"].append("sentinel-pkg")
        c1["env"]["FOO"] = "bar"
        assert "sentinel-pkg" not in c2["packages"]
        assert "FOO" not in c2["env"]

    def test_load_config_merges_yaml_and_overrides(self, tmp_path: Path) -> None:
        cfg_file = tmp_path / "config.yaml"
        cfg_file.write_text(
            "repo_name: myrepo\n"
            "max_loops: 3\n"
            "env:\n"
            "  CC: gcc\n",
            encoding="utf-8",
        )
        cfg = load_config(
            cfg_file,
            overrides={"max_loops": 7, "test_cmd": "pytest", "unused": None},
        )
        assert cfg["repo_name"] == "myrepo"
        assert cfg["max_loops"] == 7
        assert cfg["test_cmd"] == "pytest"
        assert "unused" not in cfg
        assert cfg["env"] == {"CC": "gcc"}

    def test_load_config_supports_json(self, tmp_path: Path) -> None:
        cfg_file = tmp_path / "config.json"
        cfg_file.write_text(json.dumps({"repo_name": "proj", "python": True}), encoding="utf-8")
        cfg = load_config(cfg_file)
        assert cfg["repo_name"] == "proj"
        assert cfg["python"] is True

    def test_load_config_file_handles_empty_yaml_and_errors(self, tmp_path: Path) -> None:
        empty = tmp_path / "empty.yaml"
        empty.write_text("", encoding="utf-8")
        assert load_config_file(empty) == {}

        bad = tmp_path / "bad.yaml"
        bad.write_text("- not-a-mapping\n", encoding="utf-8")
        with pytest.raises(TypeError, match="mapping"):
            load_config_file(bad)

        with pytest.raises(FileNotFoundError):
            load_config_file(tmp_path / "missing.yaml")

    def test_bundled_data_not_mutated_by_user_config_edits(self, tmp_path: Path) -> None:
        before = load_packages_data()
        cfg = load_config()
        cfg["packages"].clear()
        after = load_packages_data()
        assert before == after


class TestValidateConfig:
    def test_valid_config_passes(self, tmp_path: Path) -> None:
        repo = tmp_path / "myrepo"
        repo.mkdir()
        cfg = {
            "base_image": "registry.access.redhat.com/ubi8/ubi:8.10",
            "image_name": "demo",
            "repo_name": "myrepo",
            "max_loops": 5,
            "enable_ubi_crb": True,
            "python": True,
            "python_version": "3.11",
            "packages": ["make", "gcc"],
            "pip_packages": ["numpy"],
            "probe_commands": ["gcc --version"],
            "python_path": ["/app/repo/Python"],
            "env": {"CFLAGS": "-O2", "JOBS": 4},
            "source_builds": [{"name": "gsl-2.8", "script": "echo build"}],
        }
        res = validate_config(cfg, base_dir=tmp_path)
        assert isinstance(res, ValidationResult)
        assert res.ok is True
        assert res.errors == []
        assert res.warnings == []

    def test_non_mapping_root_fails(self) -> None:
        res = validate_config(["bad"])
        assert res.ok is False
        assert res.errors

    def test_missing_and_nonexistent_repo_name(self, tmp_path: Path) -> None:
        assert not validate_config({}).ok
        assert not validate_config({"repo_name": "   "}).ok

        res = validate_config({"repo_name": "missing_dir"}, base_dir=tmp_path)
        assert res.ok is False
        assert any("missing_dir" in e for e in res.errors)

        # check_repo_exists=False allows schema-only validation
        res_skip = validate_config({"repo_name": "missing_dir"}, check_repo_exists=False)
        assert res_skip.ok is True

    def test_type_errors_including_bool_as_int_trap(self, tmp_path: Path) -> None:
        repo = tmp_path / "repo"
        repo.mkdir()
        cfg = {
            "repo_name": str(repo),
            "base_image": "",
            "image_name": 123,
            "max_loops": True,
            "enable_ubi_crb": "yes",
            "python": 1,
            "build_cmd": ["make"],
            "packages": "gcc",
            "pip_packages": ["numpy", ""],
            "env": {"BAD": {"nested": True}},
        }
        res = validate_config(cfg)
        assert res.ok is False
        joined = "\n".join(res.errors)
        for field in (
            "base_image",
            "image_name",
            "max_loops",
            "enable_ubi_crb",
            "python",
            "build_cmd",
            "packages",
            "pip_packages",
            "env.BAD",
        ):
            assert field in joined

    def test_max_loops_zero_or_negative_fails(self, tmp_path: Path) -> None:
        repo = tmp_path / "repo"
        repo.mkdir()
        assert not validate_config({"repo_name": str(repo), "max_loops": 0}).ok
        assert not validate_config({"repo_name": str(repo), "max_loops": -2}).ok

    def test_source_builds_validation_and_duplicate_warning(self, tmp_path: Path) -> None:
        repo = tmp_path / "repo"
        repo.mkdir()
        bad_cfg = {
            "repo_name": str(repo),
            "source_builds": [
                "not-a-dict",
                {"name": "", "script": "echo ok"},
                {"name": "dup", "script": "echo 1"},
                {"name": "dup", "script": ""},
            ],
        }
        res = validate_config(bad_cfg)
        assert res.ok is False
        assert len(res.errors) == 3

        dup_ok = validate_config(
            {
                "repo_name": str(repo),
                "source_builds": [
                    {"name": "dup", "script": "echo 1"},
                    {"name": "dup", "script": "echo 2"},
                ],
            }
        )
        assert dup_ok.ok is True
        assert any("Duplicate" in w for w in dup_ok.warnings)

    def test_warnings_for_latest_blocked_unknown_and_pyver(self, tmp_path: Path) -> None:
        repo = tmp_path / "repo"
        repo.mkdir()
        cfg = {
            "repo_name": str(repo),
            "base_image": "registry.access.redhat.com/ubi8/ubi:latest",
            "packages": ["gcc", "coreutils"],
            "python_version": "3.11.4",
            "extra_repos": ["something"],
        }
        res = validate_config(cfg)
        assert res.ok is True
        joined = "\n".join(res.warnings)
        assert ":latest" in joined
        assert "coreutils" in joined
        assert "python_version" in joined
        assert "extra_repos" in joined
