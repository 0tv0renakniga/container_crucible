from __future__ import annotations

import json
import re
import shlex
import subprocess
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

_FROM_RX = re.compile(r"^FROM\s+(?:--\S+\s+)*(\S+)", re.IGNORECASE)
_ARCHIVE_RX = re.compile(r"/([^/\s'\";]+?)(?:\.tar\.gz|\.tgz|\.tar\.bz2|\.tar\.xz)(?=[\s'\";]|$)")
_CHAIN_SPLIT_RX = re.compile(r"\s*(?:&&|;|\|\|)\s*")
_DATA_DIR = (Path(__file__).resolve().parent.parent / "data").resolve()


@dataclass
class LocalImage:
    """Normalized record parsed from ``podman images -a`` output."""

    repository: str
    tag: str = "<none>"
    image_id: str = ""
    size: str = ""
    created: str = ""

    @property
    def full_ref(self) -> str:
        return f"{self.repository}:{self.tag}" if self.tag else self.repository


@dataclass
class ProjectManifest:
    """Extracted base image and dependency layers for a single project."""

    name: str
    base_image: str = ""
    packages: list[str] = field(default_factory=list)
    pip_packages: list[str] = field(default_factory=list)
    source_recipes: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not self.name.strip():
            raise ValueError("ProjectManifest.name must be a non-empty string.")
        self.name = self.name.strip()
        self.base_image = self.base_image.strip()
        self.packages = sorted({p.strip() for p in self.packages if p and p.strip()})
        self.pip_packages = sorted({p.strip() for p in self.pip_packages if p and p.strip()})
        self.source_recipes = sorted(
            {s.strip() for s in self.source_recipes if s and s.strip()}
        )


@dataclass
class ProjectDelta:
    """Packages/recipes required by a project beyond the shared golden layer."""

    name: str
    base_image: str
    extra_packages: list[str] = field(default_factory=list)
    extra_pip_packages: list[str] = field(default_factory=list)
    extra_source_recipes: list[str] = field(default_factory=list)


@dataclass
class ConsolidationReport:
    """Set-intersection golden-layer candidate and per-project deltas."""

    projects: list[str]
    common_base_images: list[str]
    shared_packages: list[str]
    shared_pip_packages: list[str]
    shared_source_recipes: list[str]
    deltas: list[ProjectDelta]

    def to_dict(self) -> dict[str, Any]:
        return {
            "projects": list(self.projects),
            "common_base_images": list(self.common_base_images),
            "shared_packages": list(self.shared_packages),
            "shared_pip_packages": list(self.shared_pip_packages),
            "shared_source_recipes": list(self.shared_source_recipes),
            "deltas": [
                {
                    "name": d.name,
                    "base_image": d.base_image,
                    "extra_packages": list(d.extra_packages),
                    "extra_pip_packages": list(d.extra_pip_packages),
                    "extra_source_recipes": list(d.extra_source_recipes),
                }
                for d in self.deltas
            ],
        }

    def render_markdown(self) -> str:
        lines = [
            "# Base-Image Consolidation Report",
            "",
            f"- **Projects:** {', '.join(f'`{p}`' for p in self.projects) or 'none'}",
            f"- **Common Base Image(s):** {', '.join(f'`{b}`' for b in self.common_base_images) or 'none (divergent)'}",
            f"- **Shared RPM Packages ({len(self.shared_packages)}):** {', '.join(f'`{p}`' for p in self.shared_packages) or 'none'}",
            f"- **Shared Pip Packages ({len(self.shared_pip_packages)}):** {', '.join(f'`{p}`' for p in self.shared_pip_packages) or 'none'}",
            f"- **Shared Source Recipes ({len(self.shared_source_recipes)}):** {', '.join(f'`{s}`' for s in self.shared_source_recipes) or 'none'}",
            "",
            "## Per-Project Deltas",
            "",
            "| Project | Base Image | Extra RPM Packages | Extra Pip Packages | Extra Source Recipes |",
            "| :--- | :--- | :--- | :--- | :--- |",
        ]
        for d in self.deltas:
            pkgs = ", ".join(f"`{p}`" for p in d.extra_packages) or "-"
            pips = ", ".join(f"`{p}`" for p in d.extra_pip_packages) or "-"
            srcs = ", ".join(f"`{s}`" for s in d.extra_source_recipes) or "-"
            lines.append(f"| `{d.name}` | `{d.base_image or '-'}` | {pkgs} | {pips} | {srcs} |")
        return "\n".join(lines) + "\n"


def _is_localhost(repository: str) -> bool:
    return repository.lower().startswith("localhost/")


def parse_podman_images(output: str, *, localhost_only: bool = False) -> list[LocalImage]:
    """Parse ``podman images -a`` output in either JSON or tabular text format."""
    stripped = output.strip()
    if not stripped:
        return []

    images: list[LocalImage] = []
    if stripped.startswith("["):
        data = json.loads(stripped)
        if not isinstance(data, list):
            raise TypeError("Expected JSON array from podman images output.")
        for entry in data:
            if not isinstance(entry, dict):
                continue
            image_id = str(entry.get("Id") or entry.get("ID") or "")
            size = str(entry.get("Size") or entry.get("VirtualSize") or "")
            created = str(entry.get("CreatedAt") or entry.get("Created") or "")
            names = entry.get("Names")
            if isinstance(names, list) and names:
                for ref in names:
                    ref_s = str(ref)
                    if ":" in ref_s.rsplit("/", 1)[-1]:
                        repo, tag = ref_s.rsplit(":", 1)
                    else:
                        repo, tag = ref_s, "<none>"
                    images.append(LocalImage(repo, tag, image_id, size, created))
            else:
                repo = str(entry.get("Repository") or "<none>")
                tag = str(entry.get("Tag") or "<none>")
                images.append(LocalImage(repo, tag, image_id, size, created))
    else:
        for idx, raw in enumerate(stripped.splitlines()):
            line = raw.strip()
            if not line:
                continue
            parts = line.split()
            if idx == 0 and parts[0].upper() == "REPOSITORY":
                continue
            if len(parts) < 3:
                continue
            repo, tag, image_id = parts[0], parts[1], parts[2]
            size = parts[-1] if len(parts) >= 4 else ""
            created = " ".join(parts[3:-1]) if len(parts) > 4 else ""
            images.append(LocalImage(repo, tag, image_id, size, created))

    if localhost_only:
        images = [img for img in images if _is_localhost(img.repository)]
    return images


def inventory_local_images(
    *,
    runner: Callable[[list[str]], tuple[int, str]] | None = None,
    localhost_only: bool = False,
) -> list[LocalImage]:
    """Query local Podman images via an injectable runner (no-daemon safe in tests)."""
    cmd = ["podman", "images", "-a", "--format", "json"]
    if runner is not None:
        rc, out = runner(cmd)
    else:
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
        except OSError:
            return []
        rc, out = proc.returncode, proc.stdout
    if rc != 0:
        return []
    return parse_podman_images(out, localhost_only=localhost_only)


def _extract_run_script(line: str) -> str:
    body = line[4:].strip()
    if body.startswith("["):
        try:
            parsed = json.loads(body)
        except json.JSONDecodeError:
            return body
        if isinstance(parsed, list) and len(parsed) >= 3 and all(isinstance(x, str) for x in parsed):
            return parsed[-1]
        if isinstance(parsed, list):
            return " ".join(str(x) for x in parsed)
    return body


def _tokens_safe(segment: str) -> list[str]:
    try:
        return shlex.split(segment)
    except ValueError:
        return segment.split()


def parse_containerfile(text: str, *, name: str) -> ProjectManifest:
    """Extract base image, RPM packages, pip packages, and source recipes from a Containerfile."""
    base_image = ""
    packages: list[str] = []
    pip_packages: list[str] = []
    source_recipes: list[str] = []

    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if not base_image:
            m_from = _FROM_RX.match(line)
            if m_from:
                base_image = m_from.group(1)
                continue
        if not line.upper().startswith("RUN "):
            continue
        script = _extract_run_script(line)
        for arch_match in _ARCHIVE_RX.finditer(script):
            source_recipes.append(arch_match.group(1))
        for seg in _CHAIN_SPLIT_RX.split(script):
            toks = _tokens_safe(seg)
            if not toks:
                continue
            # dnf install ...
            if toks[0] == "dnf" and "install" in toks[1:]:
                idx = toks.index("install") + 1
                for tok in toks[idx:]:
                    if tok.startswith("-") or tok in ("||", "true"):
                        continue
                    packages.append(tok)
            # pip install ... (skip bootstrap upgrade & local path installs)
            cmd_name = Path(toks[0]).name
            if cmd_name in ("pip", "pip3") and "install" in toks[1:]:
                idx = toks.index("install") + 1
                args = toks[idx:]
                if "-U" in args or "--upgrade" in args:
                    continue
                skip_next = False
                for tok in args:
                    if skip_next:
                        skip_next = False
                        continue
                    if tok in ("-r", "-c", "-e", "--requirement", "--constraint", "--editable"):
                        skip_next = True
                        continue
                    if tok.startswith(("-", "/")) or tok == ".":
                        continue
                    pip_packages.append(tok)

    return ProjectManifest(
        name=name,
        base_image=base_image,
        packages=packages,
        pip_packages=pip_packages,
        source_recipes=source_recipes,
    )


def load_manifest_from_containerfile(path: Path, *, name: str | None = None) -> ProjectManifest:
    """Read a Containerfile from disk into a :class:`ProjectManifest`."""
    p = Path(path)
    inferred_name = name or (p.parent.name if p.name.lower() == "containerfile" else p.stem)
    return parse_containerfile(p.read_text(encoding="utf-8"), name=inferred_name)


def load_manifests_from_json(path: Path) -> list[ProjectManifest]:
    """Load one or more manifests from a JSON file (supports ``base_quay_imgs.json`` shape)."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if isinstance(data, Mapping) and isinstance(data.get("images"), list):
        default_base = str(data.get("default_base") or "")
        items = data["images"]
        manifests: list[ProjectManifest] = []
        for entry in items:
            if isinstance(entry, Mapping):
                manifests.append(
                    ProjectManifest(
                        name=str(entry.get("name") or entry.get("image") or "unnamed"),
                        base_image=str(entry.get("image") or default_base),
                        packages=list(entry.get("packages") or ()),
                        pip_packages=list(entry.get("pip_packages") or ()),
                        source_recipes=list(entry.get("source_recipes") or ()),
                    )
                )
        return manifests
    raw_list = [data] if isinstance(data, Mapping) else data
    if not isinstance(raw_list, list):
        raise TypeError("Expected JSON object or array for manifest input.")
    result: list[ProjectManifest] = []
    for entry in raw_list:
        if not isinstance(entry, Mapping):
            raise TypeError("Each manifest entry must be a JSON object.")
        result.append(
            ProjectManifest(
                name=str(entry["name"]),
                base_image=str(entry.get("base_image") or ""),
                packages=list(entry.get("packages") or ()),
                pip_packages=list(entry.get("pip_packages") or ()),
                source_recipes=list(entry.get("source_recipes") or ()),
            )
        )
    return result


def consolidate_manifests(manifests: Sequence[ProjectManifest]) -> ConsolidationReport:
    """Compute golden-layer intersections and per-project deltas across manifests."""
    if not manifests:
        return ConsolidationReport(
            projects=[],
            common_base_images=[],
            shared_packages=[],
            shared_pip_packages=[],
            shared_source_recipes=[],
            deltas=[],
        )

    base_sets = [{m.base_image} if m.base_image else set() for m in manifests]
    pkg_sets = [set(m.packages) for m in manifests]
    pip_sets = [set(m.pip_packages) for m in manifests]
    src_sets = [set(m.source_recipes) for m in manifests]

    common_bases = sorted(set.intersection(*base_sets))
    shared_pkgs = sorted(set.intersection(*pkg_sets))
    shared_pips = sorted(set.intersection(*pip_sets))
    shared_srcs = sorted(set.intersection(*src_sets))

    shared_pkg_set = set(shared_pkgs)
    shared_pip_set = set(shared_pips)
    shared_src_set = set(shared_srcs)

    deltas = [
        ProjectDelta(
            name=m.name,
            base_image=m.base_image,
            extra_packages=sorted(set(m.packages) - shared_pkg_set),
            extra_pip_packages=sorted(set(m.pip_packages) - shared_pip_set),
            extra_source_recipes=sorted(set(m.source_recipes) - shared_src_set),
        )
        for m in manifests
    ]

    return ConsolidationReport(
        projects=[m.name for m in manifests],
        common_base_images=common_bases,
        shared_packages=shared_pkgs,
        shared_pip_packages=shared_pips,
        shared_source_recipes=shared_srcs,
        deltas=deltas,
    )


def write_consolidation_report(
    report: ConsolidationReport,
    output_path: Path,
    *,
    fmt: str = "markdown",
) -> Path:
    """Write a JSON or Markdown consolidation report outside ``src/forge/data/``."""
    out = Path(output_path).resolve()
    if out == _DATA_DIR or _DATA_DIR in out.parents:
        raise ValueError(f"Refusing to write report inside bundled data directory: {out}")
    if fmt == "json":
        content = json.dumps(report.to_dict(), indent=2) + "\n"
    elif fmt == "markdown":
        content = report.render_markdown()
    else:
        raise ValueError(f"Unsupported report format: {fmt!r} (expected 'markdown' or 'json').")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(content, encoding="utf-8")
    return out
