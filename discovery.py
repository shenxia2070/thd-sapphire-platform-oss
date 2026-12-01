"""Display entries returned by the public room directory."""

from dataclasses import dataclass

ROOM_STATES = {
    "lobby": "等待加入",
    "probe": "测速中",
    "starting": "正在开房",
    "ready": "已开局",
    "failed": "开房失败",
}


@dataclass(frozen=True)
class ListedRoom:
    id: int
    owner: str
    players: int
    capacity: int
    phase: str
    code: str
    preparing: bool
    match_state: str

    @property
    def status(self):
        if self.phase == "ready" and self.match_state:
            if self.match_state == "host-offline":
                return "等待主机重连"
            return "游戏进行中" if self.match_state == "playing" else "等待玩家入场"
        if self.phase == "lobby" and self.preparing:
            return "准备中 · 已满员" if self.players == self.capacity else "准备中"
        if self.phase == "lobby" and self.players == self.capacity:
            return "已满员"
        return ROOM_STATES[self.phase]

    @property
    def joinable(self):
        return self.phase == "lobby" and self.players < self.capacity and bool(self.code)
