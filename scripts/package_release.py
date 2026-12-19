"""Create the immutable backend bundle and React files used by SSM/S3 deployment."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import shutil
import tarfile

from release import validate_manifest


def lock_requirements(report):
    lines = ["# Generated on Amazon Linux 2023 x86_64 / Python 3.12."]
    for item in sorted(report["install"], key=lambda row: row["metadata"]["name"].lower()):
        digest = item["download_info"].get("archive_info", {}).get("hashes", {}).get("sha256")
        if not digest:
            raise ValueError("Dependency has no immutable SHA256: " + item["metadata"]["name"])
        lines.append(f"{item['metadata']['name']}=={item['metadata']['version']} --hash=sha256:{digest}")
    if len(lines) == 1:
        raise ValueError("Dependency report is empty.")
    return "\n".join(lines) + "\n"


def ignore(directory, names):
    excluded = {".git", ".github", ".venv", "venv", "__pycache__", ".codex-attachments",
                ".pytest_cache", ".ruff_cache", "training", "results", "node_modules",
                "model", "chagokdata"}
    large = {".onnx", ".pt", ".pth", ".mp4", ".avi", ".mov", ".pem", ".key"}
    return [name for name in names if name in excluded or name.startswith(".env")
            or Path(name).suffix.lower() in large]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--release-id", required=True)
    parser.add_argument("--manifest", default="release.json")
    parser.add_argument("--dependency-report", required=True)
    parser.add_argument("--dependency-platform", default="dependency-platform.json")
    args = parser.parse_args()
    manifest = validate_manifest(json.loads(Path(args.manifest).read_text(encoding="utf-8")))
    out = Path("artifacts")
    backend = out / "backend"
    (backend / "spring").mkdir(parents=True, exist_ok=True)
    jars = [p for p in Path("spring-source/build/libs").glob("*.jar") if not p.name.endswith("-plain.jar")]
    if len(jars) != 1:
        raise ValueError("Expected one executable Spring JAR.")
    shutil.copy2(jars[0], backend / "spring/app.jar")
    shutil.copytree("python-source", backend / "python", ignore=ignore)
    report = json.loads(Path(args.dependency_report).read_text(encoding="utf-8"))
    (backend / "python/requirements.lock").write_text(lock_requirements(report), encoding="utf-8")
    shutil.copy2(args.dependency_platform, backend / 'python/dependency-platform.json')
    release = {"release_id": args.release_id, "sources": manifest}
    (backend / "release.json").write_text(json.dumps(release, indent=2) + "\n", encoding="utf-8")
    shutil.copytree("react-source/dist", out / "web")
    index = out / "web/index.html"
    html = index.read_text(encoding="utf-8")
    if "</head>" not in html:
        raise ValueError("React index.html has no head element.")
    index.write_text(html.replace("</head>", f'<meta name="chagok-release" content="{args.release_id}"></head>', 1),
                     encoding="utf-8")
    archive = out / "backend.tar.gz"
    with tarfile.open(archive, "w:gz") as tar:
        for path in sorted(backend.iterdir()):
            tar.add(path, arcname=path.name)
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    (out / "backend.tar.gz.sha256").write_text(digest + "  backend.tar.gz\n", encoding="ascii")
    (out / "release.json").write_text(json.dumps(release, indent=2) + "\n", encoding="utf-8")
    print(f"Created immutable release {args.release_id}: backend archive and web files.")


if __name__ == "__main__":
    main()

