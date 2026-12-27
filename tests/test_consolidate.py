from __future__ import annotations

import json
from pathlib import Path

import pytest

from forge.registry import (
    ProjectManifest,
    consolidate_manifests,
    inventory_local_images,
    load_manifest_from_containerfile,
    load_manifests_from_json,
    parse_containerfile,
    parse_podman_images,
    write_consolidation_report,
)


class TestPodmanImageInventory:
    def test_parses_json_and_filters_localhost(self) -> None:
        raw = json.dumps(
            [
                {
                    "Id": "abc123",
                    "Names": ["localhost/forge-lanl:latest", "registry.example.com/mirror/lanl:1"],
                    "Size": "450MB",
                },
                {
                    "Id": "def456",
                    "Repository": "registry.access.redhat.com/ubi8/ubi",
                    "Tag": "8.10",
                    "Size": "210MB",
                },
                {
                    "Id": "ghi789",
                    "Names": ["localhost/forge-irbem:0.1"],
                    "Size": "300MB",
                },
            ]
        )
        all_imgs = parse_podman_images(raw)
        assert len(all_imgs) == 4
        local_imgs = parse_podman_images(raw, localhost_only=True)
        assert [img.full_ref for img in local_imgs] == [
            "localhost/forge-lanl:latest",
            "localhost/forge-irbem:0.1",
        ]

    def test_parses_tabular_text_and_injectable_runner(self) -> None:
        table = (
            "REPOSITORY                               TAG     IMAGE ID      CREATED      SIZE\n"
            "localhost/my-app                         v1      111aaa        2 days ago   120MB\n"
            "quay.io/org/base                         latest  222bbb        5 days ago   300MB\n"
        )
        imgs = parse_podman_images(table, localhost_only=True)
        assert len(imgs) == 1
        assert imgs[0].repository == "localhost/my-app"
        assert imgs[0].tag == "v1"
        assert imgs[0].image_id == "111aaa"
        assert imgs[0].size == "120MB"

        assert parse_podman_images("") == []
        assert inventory_local_images(runner=lambda cmd: (1, "boom")) == []
        json_imgs = inventory_local_images(
            runner=lambda cmd: (0, '[{"Names":["localhost/x:1"],"Id":"id1"}]'),
            localhost_only=True,
        )
        assert [i.full_ref for i in json_imgs] == ["localhost/x:1"]


class TestManifestParsing:
    def test_parse_containerfile_json_exec_and_shell_forms(self, tmp_path: Path) -> None:
        cf = tmp_path / "projA" / "Containerfile"
        cf.parent.mkdir()
        cf.write_text(
            "FROM registry.access.redhat.com/ubi8/ubi:8.10\n"
            "WORKDIR /app\n"
            'RUN ["/bin/bash", "-lc", "dnf install -y make gcc gcc-gfortran && dnf clean all"]\n'
            'RUN ["/bin/bash", "-lc", "set -eux; dnf install -y python3.11 python3.11-devel && /opt/venv/bin/pip install -U pip setuptools wheel"]\n'
            'RUN ["/bin/bash", "-lc", "pip install numpy && pip install -c /tmp/c.txt scipy"]\n'
            'RUN ["/bin/bash", "-lc", "curl -fL https://ftp.gnu.org/gnu/gsl/gsl-2.8.tar.gz -o gsl.tgz"]\n'
            "RUN dnf install -y zlib-devel\n",
            encoding="utf-8",
        )
        manifest = load_manifest_from_containerfile(cf)
        assert manifest.name == "projA"
        assert manifest.base_image == "registry.access.redhat.com/ubi8/ubi:8.10"
        assert manifest.packages == ["gcc", "gcc-gfortran", "make", "python3.11", "python3.11-devel", "zlib-devel"]
        assert manifest.pip_packages == ["numpy", "scipy"]
        assert manifest.source_recipes == ["gsl-2.8"]

    def test_load_manifests_from_json_supports_base_quay_shape(self, tmp_path: Path) -> None:
        p = tmp_path / "base_quay_imgs.json"
        p.write_text(
            json.dumps(
                {
                    "default_base": "registry.access.redhat.com/ubi8/ubi:latest",
                    "images": [{"name": "ubi8", "image": "registry.access.redhat.com/ubi8/ubi:8.10"}],
                }
            ),
            encoding="utf-8",
        )
        manifests = load_manifests_from_json(p)
        assert len(manifests) == 1
        assert manifests[0].name == "ubi8"
        assert manifests[0].base_image == "registry.access.redhat.com/ubi8/ubi:8.10"


class TestConsolidationAndReport:
    def test_empty_single_overlapping_and_disjoint_sets(self) -> None:
        empty = consolidate_manifests([])
        assert empty.projects == []
        assert empty.shared_packages == []
        assert empty.deltas == []

        single = consolidate_manifests(
            [ProjectManifest(name="only", base_image="ubi8", packages=["gcc", "make"], pip_packages=["numpy"])]
        )
        assert single.common_base_images == ["ubi8"]
        assert single.shared_packages == ["gcc", "make"]
        assert single.deltas[0].extra_packages == []

        overlap = consolidate_manifests(
            [
                ProjectManifest(
                    name="a",
                    base_image="ubi8",
                    packages=["gcc", "make", "gsl-devel"],
                    pip_packages=["numpy", "scipy"],
                    source_recipes=["gsl-2.8", "hdf5-1.14.4-3"],
                ),
                ProjectManifest(
                    name="b",
                    base_image="ubi8",
                    packages=["gcc", "make", "gcc-gfortran"],
                    pip_packages=["numpy", "matplotlib"],
                    source_recipes=["gsl-2.8"],
                ),
            ]
        )
        assert overlap.common_base_images == ["ubi8"]
        assert overlap.shared_packages == ["gcc", "make"]
        assert overlap.shared_pip_packages == ["numpy"]
        assert overlap.shared_source_recipes == ["gsl-2.8"]
        assert overlap.deltas[0].extra_packages == ["gsl-devel"]
        assert overlap.deltas[0].extra_source_recipes == ["hdf5-1.14.4-3"]
        assert overlap.deltas[1].extra_packages == ["gcc-gfortran"]
        assert overlap.deltas[1].extra_pip_packages == ["matplotlib"]

        disjoint = consolidate_manifests(
            [
                ProjectManifest(name="x", base_image="ubi8", packages=["gcc"]),
                ProjectManifest(name="y", base_image="ubi9", packages=["clang"]),
            ]
        )
        assert disjoint.common_base_images == []
        assert disjoint.shared_packages == []
        assert disjoint.deltas[0].extra_packages == ["gcc"]
        assert disjoint.deltas[1].extra_packages == ["clang"]

    def test_write_report_and_refuse_bundled_data_dir(self, tmp_path: Path) -> None:
        m1 = parse_containerfile(
            'FROM ubi8:8.10\nRUN ["/bin/bash", "-lc", "dnf install -y gcc make"]\n',
            name="m1",
        )
        m2 = parse_containerfile(
            'FROM ubi8:8.10\nRUN ["/bin/bash", "-lc", "dnf install -y gcc make cmake"]\n',
            name="m2",
        )
        report = consolidate_manifests([m1, m2])

        md_path = tmp_path / "reports" / "golden.md"
        write_consolidation_report(report, md_path, fmt="markdown")
        md = md_path.read_text(encoding="utf-8")
        assert "# Base-Image Consolidation Report" in md
        assert "`gcc`, `make`" in md
        assert "`cmake`" in md

        json_path = tmp_path / "reports" / "golden.json"
        write_consolidation_report(report, json_path, fmt="json")
        data = json.loads(json_path.read_text(encoding="utf-8"))
        assert data["shared_packages"] == ["gcc", "make"]

        data_dir = Path(__file__).resolve().parent.parent / "src" / "forge" / "data" / "bad.json"
        with pytest.raises(ValueError, match="bundled data directory"):
            write_consolidation_report(report, data_dir, fmt="json")
