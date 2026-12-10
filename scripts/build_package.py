"""Build the exact Marketplace ZIP, with a reproducible manifest and checksum."""
import argparse
import hashlib
import json
from pathlib import Path
import stat
import zipfile

ROOT = Path(__file__).resolve().parents[1]
COMPONENT = ROOT / "custom_components" / "rak_car"
REQUIRED = {"manifest.json", "__init__.py", "config_flow.py", "brand/icon.png",
            "translations/en.json", "translations/ru.json", "LICENSE",
            "client.py", "coordinator.py", "diagnostics.py"}


def build(output, version=None, release=False):
    manifest = json.loads((COMPONENT / "manifest.json").read_text())
    hacs = json.loads((ROOT / "hacs.json").read_text())
    if manifest["domain"] != "rak_car" or manifest["name"] != "RAK Car Integration":
        raise ValueError("Invalid manifest identity")
    if manifest["documentation"] != "https://github.com/kirik2606/RAK-Car-Integration":
        raise ValueError("Invalid documentation URL")
    if hacs.get("filename") != "rak_car.zip" or hacs.get("zip_release") is not True:
        raise ValueError("Invalid Marketplace asset")
    if version is not None and manifest["version"] != version:
        raise ValueError("Manifest/tag mismatch")
    if release:
        if manifest["version"] != "1.0.0":
            raise ValueError("Not the approved stable version")
        if "- [ ]" in (ROOT / "ROADMAP.md").read_text():
            raise ValueError("Release roadmap incomplete")
        evidence = json.loads((ROOT / "release_evidence.json").read_text())
        required = {"ha_core", "marketplace_ui", "migration_rollback", "rak_ha_contract",
                    "provider_schema", "owner_readonly_validation", "owner_release_approval"}
        if set(evidence) != required or not all(isinstance(v, str) and v.strip() for v in evidence.values()):
            raise ValueError("Missing release evidence")
    dirs = [p for p in (ROOT / "custom_components").iterdir() if p.is_dir()]
    if dirs != [COMPONENT]:
        raise ValueError("Expected one component")
    names = set()
    output.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as z:
        for path in sorted(COMPONENT.rglob("*")):
            if path.is_symlink():
                raise ValueError("Symlinks not allowed")
            if not path.is_file():
                continue
            name = path.relative_to(COMPONENT).as_posix()
            if "__pycache__" in path.parts or path.suffix in {".pyc", ".pyo"}:
                continue
            if path.name.startswith(".") or path.suffix not in {"", ".py", ".json", ".png", ".svg", ".yaml", ".md"}:
                raise ValueError(f"Unexpected package file {name}")
            info = zipfile.ZipInfo(name, date_time=(2020, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = (stat.S_IFREG | 0o644) << 16
            z.writestr(info, path.read_bytes())
            names.add(name)
    if not REQUIRED <= names:
        raise ValueError(f"Missing files: {REQUIRED - names}")
    with zipfile.ZipFile(output) as z:
        assert z.testzip() is None
        assert json.loads(z.read("manifest.json"))["domain"] == "rak_car"
        assert z.read("brand/icon.png").startswith(b"\x89PNG\r\n\x1a\n")
    digest = hashlib.sha256(output.read_bytes()).hexdigest()
    output.with_name(output.name + ".sha256").write_text(f"{digest}  {output.name}\n")
    print(f"Verified {output.name}, {len(names)} files, sha256={digest}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--version")
    parser.add_argument("--release", action="store_true")
    args = parser.parse_args()
    build(args.output, args.version, args.release)
