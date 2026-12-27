from __future__ import annotations

import importlib.util
import json
from pathlib import Path

_SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "scripts"


def _load_script(name: str):
    path = _SCRIPTS_DIR / f"{name}.py"
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


ci_mod = _load_script("consolidate_images")
cf_mod = _load_script("check_fleet")


class TestConsolidateImagesScript:
    def test_images_json_filtering_and_containerfile_globs(self, tmp_path: Path, capsys) -> None:
        images_file = tmp_path / "images.json"
        images_file.write_text(
            json.dumps(
                [
                    {"Id": "111", "Names": ["localhost/forge-a:1"], "Size": "100MB"},
                    {"Id": "222", "Names": ["quay.io/org/base:latest"], "Size": "200MB"},
                ]
            ),
            encoding="utf-8",
        )
        cf_a = tmp_path / "cfs" / "proj_a" / "Containerfile"
        cf_a.parent.mkdir(parents=True)
        cf_a.write_text(
            'FROM ubi8:8.10\nRUN ["/bin/bash", "-lc", "dnf install -y gcc make"]\n',
            encoding="utf-8",
        )
        cf_b = tmp_path / "cfs" / "proj_b" / "Containerfile"
        cf_b.parent.mkdir(parents=True)
        cf_b.write_text(
            'FROM ubi8:8.10\nRUN ["/bin/bash", "-lc", "dnf install -y gcc make cmake"]\n',
            encoding="utf-8",
        )

        rc = ci_mod.main(
            [
                "--images-json",
                str(images_file),
                "--containerfiles",
                str(tmp_path / "cfs" / "*" / "Containerfile"),
                "--format",
                "json",
            ]
        )
        assert rc == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["shared_packages"] == ["gcc", "make"]
        assert [img["full_ref"] for img in payload["local_images"]] == ["localhost/forge-a:1"]

    def test_output_file_and_data_dir_guardrail(self, tmp_path: Path) -> None:
        cf = tmp_path / "app" / "Containerfile"
        cf.parent.mkdir()
        cf.write_text("FROM ubi8:8.10\nRUN dnf install -y gcc\n", encoding="utf-8")

        out_md = tmp_path / "reports" / "out.md"
        rc = ci_mod.main(["--containerfiles", str(cf), "--output", str(out_md)])
        assert rc == 0
        assert "# Base-Image Consolidation Report" in out_md.read_text(encoding="utf-8")

        bad_out = Path(__file__).resolve().parent.parent / "src" / "forge" / "data" / "evil.json"
        rc_bad = ci_mod.main(
            ["--containerfiles", str(cf), "--format", "json", "--output", str(bad_out)]
        )
        assert rc_bad == 1
        assert not bad_out.exists()


class TestCheckFleetScript:
    def test_valid_fleet_with_venv_plan_passes(self, tmp_path: Path, capsys) -> None:
        repo = tmp_path / "repo"
        repo.mkdir()
        cfg_dir = tmp_path / "fleet"
        cfg_dir.mkdir()
        (cfg_dir / "a.yaml").write_text(
            f"repo_name: {repo}\n"
            "max_loops: 3\n"
            "pip_packages:\n"
            "  - numpy\n"
            "extra_python_projects:\n"
            "  - name: app\n"
            "    path: /app/extras/app\n"
            "    dependencies:\n"
            "      - core>=1.0\n"
            "  - name: core\n"
            "    path: /app/extras/core\n",
            encoding="utf-8",
        )
        (cfg_dir / "b.json").write_text(
            json.dumps({"repo_name": str(repo), "python": True}),
            encoding="utf-8",
        )

        rc = cf_mod.main([str(cfg_dir), "--format", "json"])
        assert rc == 0
        data = json.loads(capsys.readouterr().out)
        assert data["ok"] is True
        a_res = next(r for r in data["results"] if r["path"].endswith("a.yaml"))
        assert a_res["venv_plan"]["ordered"] == ["core", "app"]

    def test_validation_error_and_venv_conflict_exit_nonzero(
        self, tmp_path: Path, capsys
    ) -> None:
        repo = tmp_path / "repo"
        repo.mkdir()
        bad_cfg = tmp_path / "bad.yaml"
        bad_cfg.write_text(
            f"repo_name: {repo}\n"
            "max_loops: 0\n"
            "pip_constraints:\n"
            "  - numpy==1.26.4\n"
            "extra_python_projects:\n"
            "  - name: clash\n"
            "    path: /app/extras/clash\n"
            "    dependencies:\n"
            "      - numpy==2.0.1\n",
            encoding="utf-8",
        )
        malformed = tmp_path / "broken.yaml"
        malformed.write_text("- not-a-mapping\n", encoding="utf-8")

        rc = cf_mod.main([str(bad_cfg), str(malformed), "--format", "json"])
        assert rc == 1
        data = json.loads(capsys.readouterr().out)
        assert data["ok"] is False
        bad_res = next(r for r in data["results"] if r["path"].endswith("bad.yaml"))
        assert any("max_loops" in e for e in bad_res["errors"])
        assert any("numpy" in e for e in bad_res["errors"])

    def test_empty_directory_exits_nonzero(self, tmp_path: Path) -> None:
        empty = tmp_path / "empty"
        empty.mkdir()
        assert cf_mod.main([str(empty)]) == 1
