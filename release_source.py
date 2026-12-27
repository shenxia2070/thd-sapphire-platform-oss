"""Package the corresponding source for the public Windows release."""

import hashlib
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

ROOT = Path(__file__).resolve().parent
FILES = (
    "LICENSE", "README.md", "build.ps1", "requirements-build.txt",
    "PRIVACY.md", "privacy_notice.py", "test_privacy_notice.py", "CODE_SIGNING.md",
    "verify_build.py", "assets/design_thd_icon.py", ".github/workflows/windows.yml",
    "apply-update.ps1", "assets/thd-icon.ico", "assets/thd-icon.png", "client.py", "client_update.py",
    "discovery.py", "dota.py", "dota_window.py", "listen_room.lua", "player_history.py",
    "public_server.py", "publish-gitee.ps1", "reconnect.py", "relay.py", "release_source.py", "room.py", "selftest.py", "setup_client.py", "steam_keyvalues.py",
    "vpk.py", "workshop.py", "workshop_revision.py",
)
DEPOT_ZIP = "depotdownloader-source-3.4.0.zip"
DEPOT_SHA256 = "3bd1259ce6a26bcf0e61450e48ffd8bd5e455eae904cc4e2340a6d7773e7a5d0"


def archive():
    vendor = ROOT / "third-party" / DEPOT_ZIP
    if hashlib.sha256(vendor.read_bytes()).hexdigest() != DEPOT_SHA256:
        raise SystemExit("DepotDownloader source archive hash mismatch.")

    output = ROOT / "releases/SapphireSource.zip"
    output.parent.mkdir(exist_ok=True)
    pending = output.with_suffix(".tmp")
    try:
        with ZipFile(pending, "w", ZIP_DEFLATED) as bundle:
            for name in FILES:
                bundle.write(ROOT / name, name)
            bundle.write(ROOT / ".build/update-channel.txt", "update-channel.txt")
            bundle.write(vendor, f"third-party/{DEPOT_ZIP}")
        pending.replace(output)
    finally:
        pending.unlink(missing_ok=True)


if __name__ == "__main__":
    archive()
