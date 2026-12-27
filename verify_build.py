"""Verify a Windows CI build. No release or signing credentials needed."""

import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
from zipfile import ZipFile

import pefile
from PyInstaller.archive.readers import CArchiveReader

from client_update import VERSION
from release_source import DEPOT_ZIP, FILES


def require(condition, message):
    if not condition:
        raise ValueError(message)


def main():
    output = Path("releases")
    client = output / "Sapphire.exe"
    binary = client.read_bytes()
    require((output / "SapphireSetup.exe").read_bytes() == binary, "Installer differs")
    with pefile.PE(str(client)) as pe:
        fields = pe.FileInfo[0][0].StringTable[0].entries
        require(fields[b"ProductName"] == b"THD Sapphire Platform", "Unexpected product")
        for field in (b"ProductVersion", b"FileVersion"):
            require(fields[field].decode() == VERSION, "Version mismatch")

    package = output / "SapphirePortable.zip"
    manifest = json.loads((output / "update-manifest.json").read_text(encoding="utf-8-sig"))
    require(manifest["version"] == VERSION and manifest["size"] == package.stat().st_size
            and manifest["sha256"] == hashlib.sha256(package.read_bytes()).hexdigest(), "Manifest mismatch")
    with ZipFile(package) as portable:
        require(portable.namelist() == [client.name] and portable.read(client.name) == binary,
                "Unexpected portable contents")
    with ZipFile(output / "SapphireSource.zip") as source:
        expected = [*FILES, "update-channel.txt", f"third-party/{DEPOT_ZIP}"]
        require(sorted(source.namelist()) == sorted(expected), "Source file list mismatch")
        for name in expected:
            path = Path(".build") / name if name == "update-channel.txt" else Path(name)
            require(source.read(name) == path.read_bytes(), f"Wrong source for {name}")

    archive = CArchiveReader(str(client))
    require(archive.extract("PRIVACY.md") == Path("PRIVACY.md").read_bytes(), "Privacy notice mismatch")
    for name in archive.toc:
        path = name.lower().replace("\\", "/")
        require(not path.startswith(("waiting_ui/", "panorama/")) and not path.endswith(
            (".vxml_c", ".vjs_c", ".vcss_c", ".vpk", ".key", ".pem")), f"Unexpected data: {name}")

    with tempfile.TemporaryDirectory() as tmp:
        report = Path(tmp) / "packaged.json"
        subprocess.run([str(client.resolve()), "--self-test", "--result", str(report)],
                       check=True, timeout=180)
        results = json.loads(report.read_text(encoding="utf-8"))
        require(results.get("workshop_waiting_ui") == "passed"
                and all(value == "passed" for value in results.values()), "Client tests failed")
        print(f"Verified THD Sapphire Platform {VERSION}, {len(results)} packaged tests passed")
        print("SHA-256:", hashlib.sha256(binary).hexdigest())


if __name__ == "__main__":
    main()
