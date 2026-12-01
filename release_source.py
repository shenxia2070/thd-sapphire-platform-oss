"""Package the corresponding source for the public Windows release."""

import hashlib
from pathlib import Path
from urllib.request import urlretrieve
from zipfile import ZIP_DEFLATED, ZipFile

from dota import find_dota

ROOT = Path(__file__).resolve().parent
FILES = (
    "LICENSE", "README.md", "build.ps1", "compile-waiting-ui.ps1", "requirements-build.txt",
    "apply-update.ps1", "assets/thd-icon.ico", "assets/thd-icon.png", "client.py", "client_update.py",
    "discovery.py", "dota.py", "dota_window.py", "listen_room.lua", "player_history.py",
    "public_server.py", "publish-gitee.ps1", "reconnect.py", "relay.py", "release_source.py", "room.py", "selftest.py", "setup_client.py", "steam_keyvalues.py",
    "vpk.py", "workshop.py", "workshop_revision.py",
)
PANORAMA = (
    "panorama/layout/custom_game/thd_team_select.xml",
    "panorama/scripts/custom_game/thd_sapphire_waiting.js",
    "panorama/styles/custom_game/thd_sapphire_waiting.css",
)
DEPOT_TAG = "DepotDownloader_3.4.0"
DEPOT_ZIP = "depotdownloader-source-3.4.0.zip"
DEPOT_SHA256 = "3bd1259ce6a26bcf0e61450e48ffd8bd5e455eae904cc4e2340a6d7773e7a5d0"


def archive():
    game = find_dota()
    if game is None:
        raise SystemExit("Dota 2 is required to locate the Panorama source files.")
    content = game / "content/dota_addons/thd_public"
    vendor = ROOT / ".build" / DEPOT_ZIP
    if not vendor.is_file():
        pending = vendor.with_suffix(".tmp")
        urlretrieve(f"https://codeload.github.com/SteamRE/DepotDownloader/zip/refs/tags/{DEPOT_TAG}", pending)
        pending.replace(vendor)
    if hashlib.sha256(vendor.read_bytes()).hexdigest() != DEPOT_SHA256:
        raise SystemExit("DepotDownloader source archive hash mismatch.")

    output = ROOT / "releases/SapphireSource.zip"
    pending = output.with_suffix(".tmp")
    try:
        with ZipFile(pending, "w", ZIP_DEFLATED) as bundle:
            for name in FILES:
                bundle.write(ROOT / name, name)
            for name in PANORAMA:
                bundle.write(content / name, f"panorama-source/{name}")
            bundle.write(ROOT / ".build/update-channel.txt", "update-channel.txt")
            bundle.write(vendor, f"third-party/{DEPOT_ZIP}")
        pending.replace(output)
    finally:
        pending.unlink(missing_ok=True)


if __name__ == "__main__":
    archive()
