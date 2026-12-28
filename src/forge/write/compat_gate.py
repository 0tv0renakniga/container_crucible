from __future__ import annotations

import json
import logging
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

from forge.write.versioning import (
    NUMPY_COMPAT_PIN,
    apply_numpy_compat_pin,
    merge_constraints,
    normalize_constraints,
)

logger = logging.getLogger(__name__)
_DATA_DIR = (Path(__file__).resolve().parent.parent / "data").resolve()


def _norm_pkg(name: str) -> str:
    return name.strip().lower().replace("_", "-")


@dataclass
class VulnerabilityFinding:
    """Normalized vulnerability record ingested from Trivy, Syft, OSV, or generic JSON."""

    vuln_id: str
    package: str
    installed_version: str = ""
    fixed_version: str = ""
    severity: str = "UNKNOWN"
    source: str = "generic"

    def __post_init__(self) -> None:
        if not isinstance(self.vuln_id, str) or not self.vuln_id.strip():
            raise ValueError("VulnerabilityFinding.vuln_id must be a non-empty string.")
        if not isinstance(self.package, str) or not self.package.strip():
            raise ValueError("VulnerabilityFinding.package must be a non-empty string.")
        self.vuln_id = self.vuln_id.strip()
        self.package = _norm_pkg(self.package)
        self.installed_version = str(self.installed_version or "").strip()
        self.fixed_version = str(self.fixed_version or "").strip()
        self.severity = str(self.severity or "UNKNOWN").strip().upper()


@dataclass
class Waiver:
    """Time-bounded waiver permitting a known vulnerability finding."""

    vuln_id: str
    package: str
    owner: str
    reason: str
    expires: date

    def __post_init__(self) -> None:
        for attr in ("vuln_id", "package", "owner", "reason"):
            val = getattr(self, attr)
            if not isinstance(val, str) or not val.strip():
                raise ValueError(f"Waiver.{attr} must be a non-empty string.")
        self.vuln_id = self.vuln_id.strip()
        self.package = _norm_pkg(self.package)
        self.owner = self.owner.strip()
        self.reason = self.reason.strip()
        if isinstance(self.expires, str):
            self.expires = date.fromisoformat(self.expires)
        elif not isinstance(self.expires, date):
            raise TypeError("Waiver.expires must be a date or ISO YYYY-MM-DD string.")

    def is_active(self, today: date | None = None) -> bool:
        return (today if today is not None else date.today()) <= self.expires


@dataclass
class GateDecision:
    """Outcome of evaluating one vulnerability finding against waivers & compat gate."""

    finding: VulnerabilityFinding
    status: str  # "accepted" | "pinned_fallback" | "waived"
    applied_constraint: str | None = None
    reason: str = ""
    waiver: Waiver | None = None
    expired_waiver: Waiver | None = None


@dataclass
class CompatGateReport:
    """Structured policy/waiver summary and merged pip constraints."""

    decisions: list[GateDecision] = field(default_factory=list)
    constraints: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "constraints": list(self.constraints),
            "warnings": list(self.warnings),
            "decisions": [
                {
                    "vuln_id": d.finding.vuln_id,
                    "package": d.finding.package,
                    "installed_version": d.finding.installed_version,
                    "fixed_version": d.finding.fixed_version,
                    "severity": d.finding.severity,
                    "source": d.finding.source,
                    "status": d.status,
                    "applied_constraint": d.applied_constraint,
                    "reason": d.reason,
                    "waiver": (
                        {
                            "owner": d.waiver.owner,
                            "reason": d.waiver.reason,
                            "expires": d.waiver.expires.isoformat(),
                        }
                        if d.waiver is not None
                        else None
                    ),
                    "expired_waiver": (
                        {
                            "owner": d.expired_waiver.owner,
                            "reason": d.expired_waiver.reason,
                            "expires": d.expired_waiver.expires.isoformat(),
                        }
                        if d.expired_waiver is not None
                        else None
                    ),
                }
                for d in self.decisions
            ],
        }

    def render_markdown(self) -> str:
        lines = [
            "# Compatibility Gate & Waiver Report",
            "",
            f"- **Resulting Constraints:** {', '.join(f'`{c}`' for c in self.constraints) or 'none'}",
            f"- **Decisions:** {len(self.decisions)}",
        ]
        if self.warnings:
            lines += ["", "## Warnings", ""]
            lines.extend(f"- {w}" for w in self.warnings)
        lines += [
            "",
            "## Decisions",
            "",
            "| Vuln ID | Package | Severity | Fixed | Status | Applied Constraint | Notes |",
            "| :--- | :--- | :--- | :--- | :--- | :--- | :--- |",
        ]
        for d in self.decisions:
            fixed = d.finding.fixed_version or "-"
            pin = f"`{d.applied_constraint}`" if d.applied_constraint else "-"
            lines.append(
                f"| `{d.finding.vuln_id}` | `{d.finding.package}` | `{d.finding.severity}` | "
                f"`{fixed}` | `{d.status}` | {pin} | {d.reason} |"
            )
        return "\n".join(lines) + "\n"


def _parse_trivy(data: Mapping[str, Any]) -> list[VulnerabilityFinding]:
    out: list[VulnerabilityFinding] = []
    for res in data.get("Results") or ():
        if not isinstance(res, Mapping):
            continue
        for v in res.get("Vulnerabilities") or ():
            if not isinstance(v, Mapping):
                continue
            vid = v.get("VulnerabilityID")
            pkg = v.get("PkgName")
            if vid and pkg:
                out.append(
                    VulnerabilityFinding(
                        vuln_id=str(vid),
                        package=str(pkg),
                        installed_version=str(v.get("InstalledVersion") or ""),
                        fixed_version=str(v.get("FixedVersion") or ""),
                        severity=str(v.get("Severity") or "UNKNOWN"),
                        source="trivy",
                    )
                )
    return out


def _parse_osv(data: Mapping[str, Any]) -> list[VulnerabilityFinding]:
    out: list[VulnerabilityFinding] = []
    for res in data.get("results") or ():
        if not isinstance(res, Mapping):
            continue
        for pkg_entry in res.get("packages") or ():
            if not isinstance(pkg_entry, Mapping):
                continue
            pkg_meta = pkg_entry.get("package") or {}
            pkg_name = pkg_meta.get("name") if isinstance(pkg_meta, Mapping) else ""
            pkg_ver = pkg_meta.get("version") if isinstance(pkg_meta, Mapping) else ""
            for v in pkg_entry.get("vulnerabilities") or ():
                if not isinstance(v, Mapping) or not pkg_name:
                    continue
                vid = v.get("id")
                if not vid:
                    continue
                fixed = ""
                for aff in v.get("affected") or ():
                    if not isinstance(aff, Mapping):
                        continue
                    for rng in aff.get("ranges") or ():
                        if not isinstance(rng, Mapping):
                            continue
                        for evt in rng.get("events") or ():
                            if isinstance(evt, Mapping) and evt.get("fixed"):
                                fixed = str(evt["fixed"])
                                break
                out.append(
                    VulnerabilityFinding(
                        vuln_id=str(vid),
                        package=str(pkg_name),
                        installed_version=str(pkg_ver or ""),
                        fixed_version=fixed,
                        severity=str(v.get("severity") or "UNKNOWN"),
                        source="osv",
                    )
                )
    return out


def _parse_generic_list(items: Sequence[Any], *, source: str = "generic") -> list[VulnerabilityFinding]:
    out: list[VulnerabilityFinding] = []
    for entry in items:
        if not isinstance(entry, Mapping):
            continue
        vid = entry.get("vuln_id") or entry.get("id") or entry.get("VulnerabilityID")
        pkg = entry.get("package") or entry.get("pkg") or entry.get("name")
        if vid and pkg:
            out.append(
                VulnerabilityFinding(
                    vuln_id=str(vid),
                    package=str(pkg),
                    installed_version=str(entry.get("installed_version") or entry.get("version") or ""),
                    fixed_version=str(entry.get("fixed_version") or ""),
                    severity=str(entry.get("severity") or "UNKNOWN"),
                    source=str(entry.get("source") or source),
                )
            )
    return out


def parse_findings(payload: Any) -> list[VulnerabilityFinding]:
    """Parse Trivy, OSV, Syft/SBOM-style, or generic vulnerability JSON payloads."""
    if payload is None:
        logger.warning(
            "boundary=compat_gate event=empty_findings_payload "
            'hint="Verify scanner produced a non-empty vulnerability report"'
        )
        return []
    if isinstance(payload, list):
        return _parse_generic_list(payload)
    if not isinstance(payload, Mapping):
        logger.error(
            "boundary=compat_gate event=invalid_findings_type got_type=%s "
            'hint="Supply a JSON object or array for vulnerability findings"',
            type(payload).__name__,
        )
        raise TypeError(f"Expected JSON object or array for findings, got {type(payload).__name__}.")
    if "Results" in payload:
        return _parse_trivy(payload)
    if "results" in payload:
        return _parse_osv(payload)
    if "findings" in payload and isinstance(payload["findings"], list):
        return _parse_generic_list(payload["findings"])
    if "artifacts" in payload and isinstance(payload["artifacts"], list):
        return _parse_generic_list(payload["artifacts"], source="syft")
    logger.warning(
        "boundary=compat_gate event=generic_findings_fallback keys=%s "
        'hint="Expected Trivy Results, OSV results, findings[], or artifacts[]"',
        ",".join(sorted(str(k) for k in payload)),
    )
    return _parse_generic_list([payload])


def load_findings_file(path: Path) -> list[VulnerabilityFinding]:
    """Read vulnerability findings from a local JSON file (no network calls)."""
    raw = Path(path).read_text(encoding="utf-8")
    if not raw.strip():
        logger.warning(
            "boundary=compat_gate event=empty_findings_file path=%s "
            'hint="Confirm scanner output file is populated"',
            path,
        )
        return []
    return parse_findings(json.loads(raw))


def parse_waivers(payload: Any) -> list[Waiver]:
    """Parse waiver records from a JSON object (``{"waivers": [...]}``) or array."""
    if payload is None:
        return []
    if isinstance(payload, Mapping) and isinstance(payload.get("waivers"), list):
        items = payload["waivers"]
    elif isinstance(payload, list):
        items = payload
    else:
        logger.error(
            "boundary=compat_gate event=invalid_waivers_type got_type=%s "
            'hint="Supply a JSON array or object with a waivers list"',
            type(payload).__name__,
        )
        raise TypeError("Expected JSON array or object with 'waivers' list.")
    waivers: list[Waiver] = []
    for entry in items:
        if not isinstance(entry, Mapping):
            logger.error(
                "boundary=compat_gate event=invalid_waiver_entry got_type=%s",
                type(entry).__name__,
            )
            raise TypeError("Each waiver entry must be a mapping.")
        expires_raw = entry.get("expires")
        exp = expires_raw if isinstance(expires_raw, date) else date.fromisoformat(str(expires_raw))
        waivers.append(
            Waiver(
                vuln_id=str(entry.get("vuln_id", "")),
                package=str(entry.get("package", "")),
                owner=str(entry.get("owner", "")),
                reason=str(entry.get("reason", "")),
                expires=exp,
            )
        )
    return waivers


def load_waivers_file(path: Path) -> list[Waiver]:
    """Read waiver definitions from a local JSON file."""
    raw = Path(path).read_text(encoding="utf-8")
    if not raw.strip():
        logger.warning(
            "boundary=compat_gate event=empty_waivers_file path=%s",
            path,
        )
        return []
    return parse_waivers(json.loads(raw))


def _match_waiver(finding: VulnerabilityFinding, waivers: Sequence[Waiver]) -> Waiver | None:
    exact = next(
        (w for w in waivers if w.package == finding.package and w.vuln_id == finding.vuln_id),
        None,
    )
    if exact is not None:
        return exact
    return next(
        (w for w in waivers if w.package == finding.package and w.vuln_id == "*"),
        None,
    )


def evaluate_compat_gate(
    findings: Sequence[VulnerabilityFinding],
    *,
    compat_check: Callable[[VulnerabilityFinding], bool] | None = None,
    waivers: Sequence[Waiver] = (),
    base_constraints: Sequence[str] = (),
    fallback_pins: Mapping[str, str] | None = None,
    today: date | None = None,
) -> CompatGateReport:
    """Evaluate candidate remediation upgrades against waivers and compatibility checks.

    Reuses :func:`merge_constraints` and :func:`apply_numpy_compat_pin` from
    ``forge.write.versioning`` so resulting constraints match ``render_containerfile()``.
    """
    ref_date = today if today is not None else date.today()
    check = compat_check if compat_check is not None else (lambda _f: True)
    norm_fallbacks = {_norm_pkg(k): v.strip() for k, v in (fallback_pins or {}).items()}
    constraints = normalize_constraints(base_constraints)
    decisions: list[GateDecision] = []
    warnings: list[str] = []

    for finding in findings:
        waiver = _match_waiver(finding, waivers)
        expired: Waiver | None = None
        if waiver is not None:
            if waiver.is_active(ref_date):
                decisions.append(
                    GateDecision(
                        finding=finding,
                        status="waived",
                        reason=(
                            f"Active waiver by {waiver.owner} until "
                            f"{waiver.expires.isoformat()}: {waiver.reason}"
                        ),
                        waiver=waiver,
                    )
                )
                continue
            expired = waiver
            logger.warning(
                "boundary=compat_gate event=waiver_expired vuln_id=%s package=%s expires=%s "
                'hint="Renew waiver or remediate vulnerability"',
                finding.vuln_id,
                finding.package,
                waiver.expires.isoformat(),
            )
            warnings.append(
                f"Expired waiver for {finding.vuln_id} ({finding.package}, "
                f"expired {waiver.expires.isoformat()}); re-evaluating via compatibility gate."
            )

        if check(finding):
            pin: str | None = None
            if finding.fixed_version:
                pin = f"{finding.package}>={finding.fixed_version}"
                constraints = merge_constraints(constraints, [pin])
            decisions.append(
                GateDecision(
                    finding=finding,
                    status="accepted",
                    applied_constraint=pin,
                    reason=(
                        "Passed compatibility gate; upgrade accepted."
                        if expired is None
                        else "Expired waiver re-evaluated: passed compatibility gate."
                    ),
                    expired_waiver=expired,
                )
            )
            continue

        # Compatibility gate failed -> apply fallback pin.
        if finding.package in norm_fallbacks:
            fallback = norm_fallbacks[finding.package]
            constraints = merge_constraints(constraints, [fallback])
        elif finding.package == "numpy":
            fallback = NUMPY_COMPAT_PIN
            constraints = apply_numpy_compat_pin(constraints, numpy_compat_failed=True)
        elif finding.installed_version:
            fallback = f"{finding.package}=={finding.installed_version}"
            constraints = merge_constraints(constraints, [fallback])
        else:
            fallback = None

        if fallback is None:
            logger.error(
                "boundary=compat_gate event=gate_rejected_no_fallback vuln_id=%s package=%s "
                'hint="Provide fallback_pins or installed_version so a safe pin can be applied"',
                finding.vuln_id,
                finding.package,
            )
        else:
            logger.warning(
                "boundary=compat_gate event=gate_rejected vuln_id=%s package=%s fallback=%s "
                'hint="Review fallback pin or update package compatibility"',
                finding.vuln_id,
                finding.package,
                fallback,
            )

        decisions.append(
            GateDecision(
                finding=finding,
                status="pinned_fallback",
                applied_constraint=fallback,
                reason=(
                    "Compatibility gate failed; applied fallback pin."
                    if expired is None
                    else "Expired waiver re-evaluated: compatibility gate failed; applied fallback pin."
                ),
                expired_waiver=expired,
            )
        )

    return CompatGateReport(decisions=decisions, constraints=constraints, warnings=warnings)


def write_compat_report(
    report: CompatGateReport,
    output_path: Path,
    *,
    fmt: str = "markdown",
) -> Path:
    """Write policy/waiver report outside ``src/forge/data/``."""
    out = Path(output_path).resolve()
    if out == _DATA_DIR or _DATA_DIR in out.parents:
        logger.error(
            "boundary=compat_gate event=data_dir_guardrail path=%s "
            'hint="Write compat reports outside src/forge/data/"',
            out,
        )
        raise ValueError(f"Refusing to write report inside bundled data directory: {out}")
    if fmt == "json":
        content = json.dumps(report.to_dict(), indent=2) + "\n"
    elif fmt == "markdown":
        content = report.render_markdown()
    else:
        logger.error(
            "boundary=compat_gate event=unsupported_report_format fmt=%r "
            'hint="Use fmt=markdown or fmt=json"',
            fmt,
        )
        raise ValueError(f"Unsupported report format: {fmt!r} (expected 'markdown' or 'json').")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(content, encoding="utf-8")
    return out
