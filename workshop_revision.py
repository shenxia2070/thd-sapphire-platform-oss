"""Fetch and validate the public Sapphire Workshop release metadata."""

from dataclasses import dataclass
from datetime import datetime
from http.client import HTTPException
import json
import re
import time
from urllib.parse import urlencode
from urllib.request import Request, urlopen


APP_ID = "570"
WORKSHOP = "2068130513"
DETAILS_API = "https://api.steampowered.com/ISteamRemoteStorage/GetPublishedFileDetails/v1/"
REVISION_ERRORS = (OSError, HTTPException, ValueError, KeyError, IndexError, TypeError)


@dataclass(frozen=True)
class Revision:
    updated: int
    size: int
    manifest: str

    @property
    def date(self):
        return datetime.fromtimestamp(self.updated).strftime("%Y-%m-%d %H:%M")


def latest_revision(timeout=8):
    data = urlencode({"itemcount": 1, "publishedfileids[0]": WORKSHOP}).encode()
    with urlopen(Request(DETAILS_API, data=data), timeout=timeout) as response:
        entries = json.load(response)["response"]["publishedfiledetails"]
    item = entries[0]
    if (not isinstance(item, dict) or item.get("result") != 1 or str(item.get("publishedfileid")) != WORKSHOP
            or str(item.get("consumer_app_id")) != APP_ID):
        raise ValueError("Steam 未返回蓝宝石地图的发布信息。")
    return parse_revision(int(item["time_updated"]), int(item["file_size"]), str(item["hcontent_file"]))


def parse_revision(updated, size, manifest):
    if not (type(updated) is int and 0 < updated <= time.time() + 86400
            and type(size) is int and size > 0
            and isinstance(manifest, str) and re.fullmatch(r"[1-9]\d{0,19}", manifest)):
        raise ValueError("Steam 返回的地图版本无效。")
    return Revision(updated, size, manifest)
