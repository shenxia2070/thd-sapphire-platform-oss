"""Read the public Sapphire player page data by Dota 2 account ID."""

from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime
from http.client import HTTPException
import json
from urllib.parse import urlencode
from urllib.request import Request, urlopen

SITE = "https://lykfw.vip"
UNAVAILABLE = "—"


@dataclass(frozen=True)
class History:
    name: str
    total: int | None
    win_rate: str
    kda: str
    old_score: str
    heroes: list
    recent: list


@dataclass(frozen=True)
class LadderEntry:
    rating: int
    position: int | None
    conservative: int
    core: int
    support: int
    wins: int
    games: int

    @property
    def label(self):
        return f"{self.rating} 分" if self.position is not None else f"{self.rating} 分 · 定级中"

    @property
    def details(self):
        if self.position is None:
            status = f"定级中 {self.games}/3"
        else:
            status = f"第 {self.position} 名 · 保守分 {self.conservative}"
        return f"{status}\n核心 {self.core} · 辅助 {self.support}\n{self.wins} 胜 / {self.games} 场"


def page_url(account):
    return f"{SITE}/#/player/{account}"


def _read(path):
    request = Request(SITE + path, headers={"Accept": "application/json"})
    try:
        with urlopen(request, timeout=7) as response:
            return json.load(response)
    except HTTPException as error:
        raise OSError("Incomplete response from player history site") from error


def _optional(path, kind):
    try:
        result = _read(path)
    except (OSError, ValueError):
        return None
    return result if isinstance(result, kind) else None


def _rate(wins, games):
    return f"{100 * wins / games:.0f}%" if games else UNAVAILABLE


def _kda(kills, deaths, assists, precision):
    return f"{(kills + assists) / max(1, deaths):.{precision}f}"


def _match_time(value):
    try:
        return datetime.fromisoformat(value).astimezone().strftime("%Y-%m-%d %H:%M")
    except (TypeError, ValueError, OSError, OverflowError):
        return UNAVAILABLE


def fetch_ladder():
    ladder = _read("/api/ladder/ranklist")
    entries = {}
    for group in ("ranked", "placement"):
        rows = ladder[group]
        if not isinstance(rows, list):
            raise ValueError("无效的天梯榜")
        for index, row in enumerate(rows, 1):
            entries[str(row["sid"])] = LadderEntry(
                row["rating"], index if group == "ranked" else None, row["conservative"],
                row["ratingCore"], row["ratingSup"], row["wins"], row["games"],
            )
    return entries


def fetch(account):
    query = urlencode({"sid": account})
    payload = _read(f"/api/user?{query}")
    if not isinstance(payload, dict) or payload.get("success") is not True:
        raise ValueError("无法读取玩家资料")
    data = payload.get("data")
    users = data if isinstance(data, list) else [data]
    user = next((item for item in users if isinstance(item, dict) and str(item.get("sid")) == account), None)
    if user is None:
        return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        records = pool.submit(_optional, f"/api/match/record?{query}", list)
        names = pool.submit(_optional, "/data/names.json", dict)
    return _summarize(account, user, records.result(), names.result())


def _summarize(account, user, records, names):
    heroes = defaultdict(list)
    hero_names = (names or {}).get("hero", {})
    recent = []
    wins = kills = deaths = assists = 0
    matches = sorted(
        (row for row in (records or []) if str(row.get("sid")) == account),
        key=lambda row: row.get("createAt") or "", reverse=True,
    )
    for row in matches:
        hero = row["hero"]
        win = bool(row["win"])
        k, d, a = (row.get(stat) or 0 for stat in ("kill", "death", "assist"))
        wins += win
        kills += k
        deaths += d
        assists += a
        heroes[hero].append((win, k, d, a))
        if len(recent) < 20:
            minutes, seconds = divmod(row.get("time") or 0, 60)
            recent.append((hero_names.get(hero, hero), "胜" if win else "负",
                           f"{k} / {d} / {a}", f"{minutes}:{seconds:02}",
                           _match_time(row.get("createAt"))))

    pool = []
    for hero in sorted(heroes, key=lambda name: len(heroes[name]), reverse=True)[:4]:
        entries = heroes[hero]
        hero_wins, k, d, a = map(sum, zip(*entries))
        pool.append((hero_names.get(hero, hero), len(entries), _rate(hero_wins, len(entries)), _kda(k, d, a, 1)))
    score = user.get("score")
    return History(
        name=user.get("username") or account,
        total=len(matches) if records is not None else None,
        win_rate=_rate(wins, len(matches)),
        kda=_kda(kills, deaths, assists, 2) if matches else UNAVAILABLE,
        old_score=str(round(score)) if isinstance(score, (int, float)) else UNAVAILABLE,
        heroes=pool,
        recent=recent,
    )
