from __future__ import annotations

import importlib.util
import json
from pathlib import Path

from forge.config.loader import load_config_file
from forge.config.validator import validate_config

_ROOT = Path(__file__).resolve().parent.parent


def _load_script(name: str):
    path = _ROOT / "scripts" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


gen_mod = _load_script("gen_config")
chk_mod = _load_script("check_config")


class TestGenAndCheckScripts:
    def test_gen_config_python_repo_passes_check_config(self, tmp_path: Path) -> None:
        repo = tmp_path / "pyapp"
        (repo / "tests").mkdir(parents=True)
        (repo / "pyproject.toml").write_text('[project]\nname = "pyapp"\n', encoding="utf-8")
        (repo / "tests" / "test_app.py").write_text("def test_ok(): pass\n", encoding="utf-8")

        out_cfg = tmp_path / "out" / "config.yaml"
        rc_gen = gen_mod.main(
            ["--repo", str(repo), "--with-hardening", "--output", str(out_cfg)]
        )
        assert rc_gen == 0
        raw = out_cfg.read_text(encoding="utf-8")
        assert "runtime_user:" in raw
        assert "verify_read_only: true" in raw
        assert "test_cmd: pytest tests" in raw

        rc_chk = chk_mod.main([str(out_cfg)])
        assert rc_chk == 0

    def test_gen_config_emits_submodule_hint_for_config_pl_and_makefile(
        self, tmp_path: Path, capsys
    ) -> None:
        repo = tmp_path / "native"
        repo.mkdir()
        (repo / "Makefile").write_text("all:\n\t@true\n", encoding="utf-8")
        (repo / "Config.pl").write_text("#!/usr/bin/env perl\n", encoding="utf-8")

        rc = gen_mod.main(["--repo", str(repo)])
        assert rc == 0
        out = capsys.readouterr().out
        assert "Config.pl detected" in out
        assert "# submodule_builds:" in out

        # JSON output omits comments and stays parseable
        json_cfg = tmp_path / "cfg.json"
        assert gen_mod.main(["--repo", str(repo), "--output", str(json_cfg)]) == 0
        parsed = json.loads(json_cfg.read_text(encoding="utf-8"))
        assert parsed["repo_name"] == str(repo.resolve())
        assert chk_mod.main([str(json_cfg), "--format", "json"]) == 0

    def test_gen_config_rejects_missing_repo_and_data_dir(self, tmp_path: Path) -> None:
        assert gen_mod.main(["--repo", str(tmp_path / "nope")]) == 1
        repo = tmp_path / "r"
        repo.mkdir()
        (repo / "Makefile").write_text("all:\n\t@true\n", encoding="utf-8")
        bad_out = _ROOT / "src" / "forge" / "data" / "should_not_exist.yaml"
        assert gen_mod.main(["--repo", str(repo), "--output", str(bad_out)]) == 1
        assert not bad_out.exists()

    def test_check_config_reports_venv_conflict_and_missing_file(self, tmp_path: Path) -> None:
        assert chk_mod.main([str(tmp_path / "missing.yaml")]) == 1

        repo = tmp_path / "repo"
        repo.mkdir()
        bad = tmp_path / "bad.yaml"
        bad.write_text(
            f"repo_name: {repo}\n"
            "pip_constraints:\n"
            "  - numpy==1.26.4\n"
            "extra_python_projects:\n"
            "  - name: clash\n"
            "    path: /app/extras/clash\n"
            "    dependencies:\n"
            "      - numpy==2.0.0\n",
            encoding="utf-8",
        )
        assert chk_mod.main([str(bad)]) == 1

    def test_all_example_configs_validate_cleanly(self) -> None:
        example_files = sorted((_ROOT / "examples").glob("*.yaml"))
        assert [p.name for p in example_files] == [
            "basic_python.yaml",
            "hardened_readonly.yaml",
            "staged_native.yaml",
        ]
        for path in example_files:
            cfg = load_config_file(path)
            res = validate_config(cfg, check_repo_exists=False)
            assert res.ok is True, f"{path.name} failed validation: {res.errors}"
            assert res.warnings == [], f"{path.name} emitted warnings: {res.warnings}"
