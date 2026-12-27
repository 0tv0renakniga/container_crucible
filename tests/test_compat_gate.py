from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import pytest

from forge.write import (
    NUMPY_COMPAT_PIN,
    VulnerabilityFinding,
    Waiver,
    evaluate_compat_gate,
    load_findings_file,
    load_waivers_file,
    parse_findings,
    parse_waivers,
    render_containerfile,
    write_compat_report,
)


class TestIngestion:
    def test_parses_trivy_osv_and_generic_findings(self, tmp_path: Path) -> None:
        trivy = {
            "Results": [
                {
                    "Vulnerabilities": [
                        {
                            "VulnerabilityID": "CVE-2026-0001",
                            "PkgName": "numpy",
                            "InstalledVersion": "1.26.4",
                            "FixedVersion": "2.0.2",
                            "Severity": "high",
                        }
                    ]
                }
            ]
        }
        t_findings = parse_findings(trivy)
        assert len(t_findings) == 1
        assert t_findings[0].source == "trivy"
        assert t_findings[0].severity == "HIGH"
        assert t_findings[0].fixed_version == "2.0.2"

        osv = {
            "results": [
                {
                    "packages": [
                        {
                            "package": {"name": "PyYAML", "version": "6.0.0"},
                            "vulnerabilities": [
                                {
                                    "id": "GHSA-xxxx",
                                    "severity": "medium",
                                    "affected": [
                                        {"ranges": [{"events": [{"introduced": "0"}, {"fixed": "6.0.5"}]}]}
                                    ],
                                }
                            ],
                        }
                    ]
                }
            ]
        }
        o_findings = parse_findings(osv)
        assert len(o_findings) == 1
        assert o_findings[0].package == "pyyaml"
        assert o_findings[0].fixed_version == "6.0.5"
        assert o_findings[0].source == "osv"

        f_path = tmp_path / "findings.json"
        f_path.write_text(json.dumps({"findings": [{"id": "CVE-1", "package": "scipy", "fixed_version": "1.14.0"}]}), encoding="utf-8")
        assert load_findings_file(f_path)[0].package == "scipy"

        assert parse_findings(None) == []
        with pytest.raises(TypeError):
            parse_findings("bad")

    def test_waiver_parsing_and_validation(self, tmp_path: Path) -> None:
        w_path = tmp_path / "waivers.json"
        w_path.write_text(
            json.dumps(
                {
                    "waivers": [
                        {
                            "vuln_id": "CVE-2026-9999",
                            "package": "pillow",
                            "owner": "sec-team",
                            "reason": "no image parsing path",
                            "expires": "2027-01-31",
                        }
                    ]
                }
            ),
            encoding="utf-8",
        )
        waivers = load_waivers_file(w_path)
        assert len(waivers) == 1
        assert waivers[0].is_active(date(2026, 12, 26)) is True
        assert waivers[0].is_active(date(2027, 2, 1)) is False

        with pytest.raises(ValueError, match="owner"):
            Waiver(vuln_id="CVE-1", package="a", owner="", reason="x", expires=date(2027, 1, 1))
        with pytest.raises(TypeError):
            parse_waivers("not-valid")


class TestCompatGateEvaluation:
    def test_accepted_vs_pinned_fallback_and_containerfile_integration(self) -> None:
        f_scipy = VulnerabilityFinding(
            vuln_id="CVE-2026-100",
            package="scipy",
            installed_version="1.11.0",
            fixed_version="1.14.1",
            severity="MEDIUM",
        )
        f_numpy = VulnerabilityFinding(
            vuln_id="CVE-2026-200",
            package="numpy",
            installed_version="1.26.4",
            fixed_version="2.0.2",
            severity="HIGH",
        )
        f_other = VulnerabilityFinding(
            vuln_id="CVE-2026-300",
            package="h5py",
            installed_version="3.10.0",
            fixed_version="3.12.0",
            severity="LOW",
        )

        report = evaluate_compat_gate(
            [f_scipy, f_numpy, f_other],
            compat_check=lambda f: f.package == "scipy",
            base_constraints=["scipy>=1.10"],
        )
        by_pkg = {d.finding.package: d for d in report.decisions}
        assert by_pkg["scipy"].status == "accepted"
        assert by_pkg["scipy"].applied_constraint == "scipy>=1.14.1"
        assert by_pkg["numpy"].status == "pinned_fallback"
        assert by_pkg["numpy"].applied_constraint == NUMPY_COMPAT_PIN
        assert by_pkg["h5py"].status == "pinned_fallback"
        assert by_pkg["h5py"].applied_constraint == "h5py==3.10.0"

        # Resulting constraints plug directly into render_containerfile()
        assert "scipy>=1.14.1" in report.constraints
        assert "numpy<2" in report.constraints
        assert "h5py==3.10.0" in report.constraints
        cf = render_containerfile(
            base_image="registry.access.redhat.com/ubi8/ubi:8.10",
            repo="proj",
            packages=["gcc"],
            build_cmd="cd /app/repo && pip install .",
            python=True,
            pip_packages=["numpy", "scipy", "h5py"],
            constraints=report.constraints,
            enable_crb=False,
        )
        assert "numpy<2" in cf
        assert "scipy>=1.14.1" in cf

    def test_active_waiver_honored_and_expired_waiver_reevaluated(self) -> None:
        today = date(2026, 12, 26)
        f_active = VulnerabilityFinding(
            vuln_id="CVE-2026-1",
            package="pillow",
            installed_version="10.0.0",
            fixed_version="10.4.0",
            severity="HIGH",
        )
        f_expired = VulnerabilityFinding(
            vuln_id="CVE-2026-2",
            package="numpy",
            installed_version="1.26.4",
            fixed_version="2.0.2",
            severity="CRITICAL",
        )
        waivers = [
            Waiver(
                vuln_id="CVE-2026-1",
                package="pillow",
                owner="alice",
                reason="unused code path",
                expires=date(2027, 1, 1),
            ),
            Waiver(
                vuln_id="CVE-2026-2",
                package="numpy",
                owner="bob",
                reason="waiting on scipy",
                expires=date(2026, 12, 1),
            ),
        ]
        report = evaluate_compat_gate(
            [f_active, f_expired],
            compat_check=lambda _f: False,
            waivers=waivers,
            today=today,
        )
        by_id = {d.finding.vuln_id: d for d in report.decisions}
        assert by_id["CVE-2026-1"].status == "waived"
        assert by_id["CVE-2026-1"].waiver is not None
        assert by_id["CVE-2026-1"].waiver.owner == "alice"

        assert by_id["CVE-2026-2"].status == "pinned_fallback"
        assert by_id["CVE-2026-2"].applied_constraint == "numpy<2"
        assert by_id["CVE-2026-2"].expired_waiver is not None
        assert any("Expired waiver" in w and "CVE-2026-2" in w for w in report.warnings)

    def test_write_report_and_refuse_bundled_data_dir(self, tmp_path: Path) -> None:
        finding = VulnerabilityFinding(
            vuln_id="CVE-2026-500",
            package="numpy",
            installed_version="1.26.4",
            fixed_version="2.0.2",
            severity="HIGH",
        )
        report = evaluate_compat_gate([finding], compat_check=lambda _f: False)

        md_out = tmp_path / "policy" / "gate.md"
        write_compat_report(report, md_out, fmt="markdown")
        md = md_out.read_text(encoding="utf-8")
        assert "# Compatibility Gate & Waiver Report" in md
        assert "`numpy<2`" in md
        assert "`pinned_fallback`" in md

        json_out = tmp_path / "policy" / "gate.json"
        write_compat_report(report, json_out, fmt="json")
        data = json.loads(json_out.read_text(encoding="utf-8"))
        assert data["constraints"] == ["numpy<2"]
        assert data["decisions"][0]["status"] == "pinned_fallback"

        bad_out = Path(__file__).resolve().parent.parent / "src" / "forge" / "data" / "gate.json"
        with pytest.raises(ValueError, match="bundled data directory"):
            write_compat_report(report, bad_out, fmt="json")
