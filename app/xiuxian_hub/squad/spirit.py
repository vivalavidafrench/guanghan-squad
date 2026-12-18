"""灵界三本（魔金山脉、冥河之地、天渊巡界）：在小群被点名后，替本号入队、出招，跟到结算。

小群里只听名单里寶典账号的召集和分工；能不能进、该发什么，一律以游戏群的官方面板为准。
规则和寶典自己的队员共用 ``games/spirit_squad.py``，这里只管收发、记账和重启续接。
"""
from __future__ import annotations

import asyncio
import zlib
from typing import Any

from ..core.parsing import plain
from ..games import expeditions as exp
from ..games import guanghan as gh
from ..games import spirit_squad as game

NO_ORDER = ("取消", "不要", "不用", "别发")


def call_of(text: str, me: str) -> tuple[str, str] | None:
    """小群召集：点到本号、写明哪个本和入队指令，才回 (副本, 队长)。"""
    text = plain(text)
    if me not in gh.names_in(text) or any(word in text for word in NO_ORDER):
        return None
    kinds = [kind for kind, name in exp.NAMES.items() if name in text and exp.JOIN[kind] in text]
    leader = game.LEADER.search(text)
    return (kinds[0], exp.actor(leader[1]) if leader else "") if len(kinds) == 1 else None


class SpiritRun:
    CALL_FRESH = 90.0            # 召集贴出来这么久就不跟了
    FIND_SECONDS, FIND_GAP = 25.0, 3.0
    JOIN_MARGIN = 6.0            # 招募只剩这么久就不进了
    GUIDE_WAIT = 3.0             # 天渊每段先等一会儿，看队长有没有给本号派活
    HISTORY_GAP = 6.0

    def __init__(self, agent: Any) -> None:
        self.agent = agent
        self.chat_id = int(getattr(agent.port, "summon_id", 0) or 0)
        self.data: dict[str, Any] = agent.state.setdefault("spirit", {})
        for key, empty in (("calls", []), ("learned", {}), ("room", None)):
            self.data.setdefault(key, empty)
        self.finding = False
        self.joining = False         # 入队指令还没发完：回执可能先到，等拿到自己那条的编号再读
        self.polled = 0.0

    @property
    def room(self) -> dict[str, Any] | None:
        return self.data["room"]

    @property
    def busy(self) -> bool:
        return self.finding or self.room is not None

    def _finish(self, note: str) -> None:
        name = exp.NAMES[self.room["kind"]]
        self.data["room"] = None
        self.agent._save()
        self.agent.log(f"{name}：{note}")

    # ---- 小群 --------------------------------------------------------------------------------
    def hear(self, msg: Any) -> None:
        agent = self.agent
        sender = exp.actor(msg.sender_username)
        if msg.forwarded or sender == agent.me or sender not in agent.team["spirit_callers"]:
            return
        room = self.room
        if room is not None and sender in (room["captain"], room["caller"]) and msg.date >= room["invited"] - 3:
            order = game.assignment(room["kind"], msg.text, agent.me)
            if order and room["guide"].get(order[0]) != order[1]:
                room["guide"][order[0]] = order[1]
                agent._save()
        call = call_of(msg.text, agent.me)
        key = f"{msg.chat_id}:{msg.id}"
        if not call or key in self.data["calls"] or agent.clock() - msg.date > self.CALL_FRESH:
            return
        self.data["calls"] = [*self.data["calls"], key][-50:]
        agent._save()
        kind, leader = call
        if self.busy or agent.run is not None:
            agent.log(f"{exp.NAMES[kind]}：收到召集，本号还在别的局里，不去")
            return
        if leader and leader not in agent.team["spirit_callers"]:
            agent.log(f"{exp.NAMES[kind]}：队长不在名单里，不去")
            return
        self.finding = True
        agent._spawn(self._answer(kind, sender, leader or sender, msg.date))

    async def _find(self, kind: str, leader: str) -> tuple[Any, int] | None:
        """在游戏群里找到这位队长还在招募的那张官方召集卡；找不准就不进。"""
        agent, until = self.agent, self.agent.clock() + self.FIND_SECONDS
        while True:
            found = []
            for chat_id in agent.chats:
                try:
                    rows = await agent.port.recent(chat_id, min_id=0, limit=100)
                except Exception:  # noqa: BLE001 - 翻不到历史就用收到过的
                    rows = []
                known = {m.id: m for m in (*(m for m in agent.heard if m.chat_id == chat_id), *rows)}
                official = [known[i] for i in sorted(known, reverse=True) if known[i].is_official and not known[i].forwarded]
                for index, msg in enumerate(official):
                    card = game.opening(kind, msg.text)
                    if not card or card[0] != leader or not -10 <= agent.clock() - msg.date < card[1] - self.JOIN_MARGIN:
                        continue
                    if not any(m.top_id == msg.top_id and game.closed(kind, m.text) for m in official[:index]):
                        found.append((msg, card[1]))
                    break                            # 只看这位队长最新的一张
            if found:
                return max(found, key=lambda row: row[0].date)
            if agent.clock() >= until:
                return None
            await asyncio.sleep(self.FIND_GAP)

    async def _answer(self, kind: str, caller: str, leader: str, called_at: float) -> None:
        agent, name = self.agent, exp.NAMES[kind]
        try:
            found = await self._find(kind, leader)
            if found is None or agent.run is not None:
                agent.log(f"{name}：没找到 {leader} 还在招募的召集，不去")
                return
            card, seconds = found
            room = {"kind": kind, "chat": card.chat_id, "topic": card.top_id, "open_id": card.id, "captain": leader,
                    "caller": caller, "invited": min(called_at, agent.clock()), "start_by": card.date + seconds,
                    "expires": card.date + game.LIMIT[kind], "join_id": 0, "confirmed": False,
                    "segment": 0, "seen": [], "acted": [], "guide": {}}
            self.data["room"], self.polled = room, 0.0
            self.joining = True
            agent._save()                            # 先落盘再发：重启后接着跟这一局，不会再进一次
        finally:
            self.finding = False
        try:
            room["join_id"] = await agent.port.send(card.chat_id, exp.JOIN[kind], reply_to=card.top_id or None)
        except Exception as exc:  # noqa: BLE001 - 发送报错不等于没发出去，等名单确认
            agent.log(f"{name}：{exp.JOIN[kind]} 发送未确认（{type(exc).__name__}），等名单")
        finally:
            self.joining = False
        if self.room is not room:
            return
        agent._save()
        agent.log(f"{name}：随 {leader} 去，已发 {exp.JOIN[kind]}")
        self.read([m for m in agent.heard if m.id > card.id])

    # ---- 跟局 --------------------------------------------------------------------------------
    def read(self, rows: list[Any]) -> None:
        """按顺序读官方消息；同一条（含编辑过的同一版）只读一次。"""
        agent, room = self.agent, self.room
        if room is None or self.joining:
            return
        kind, me, changed = room["kind"], agent.me, False
        for msg in sorted(rows, key=lambda m: m.id):
            if (not msg.is_official or msg.forwarded or msg.chat_id != room["chat"] or msg.top_id != room["topic"]
                    or msg.id < room["open_id"] or (msg.posted or msg.date) < room["invited"] - 3):
                continue
            body = plain(msg.text)
            direct = bool(room["join_id"]) and msg.reply_to_msg_id == room["join_id"]
            key = f"{msg.id}:{zlib.crc32(msg.text.encode())}"
            if (not direct and not game.RELATED[kind].search(body)) or key in room["seen"] or "帮助】" in body:
                continue
            room["seen"], changed = [*room["seen"], key][-100:], True
            card = game.opening(kind, body)
            if card:
                if msg.id > room["open_id"] and card[0] == room["captain"]:
                    return self._finish("队长又开了一局，上一局没看到结算，记未确认")
                continue
            names = set(gh.names_in(body))
            if exp.is_disbanded(kind, body) and (not names or names & {me, room["captain"]}):
                return self._finish("散队了")
            if game.departed(body, me):
                return self._finish("本号已离队")
            if direct and not room["confirmed"]:
                if game.joined(kind, body, me, room["captain"]):
                    room["confirmed"] = True
                    agent.log(f"{exp.NAMES[kind]}：已入队，等开战")
                elif game.rejected(kind, body):
                    return self._finish(f"没能入队：{body.strip().splitlines()[0][:60]}")
            learned = self.data["learned"].setdefault(kind, {})
            action = game.advance(room, body, me, learned)
            while len(learned) > 300:
                learned.pop(next(iter(learned)))
            if room.get("end"):
                return self._finish(room["end"])
            posted = msg.posted or msg.date
            if not action or action[0] in room["acted"] or posted < room.get("panel_time", 0):
                continue
            step, command, window = action
            if (room.get("pending") or {}).get("step") == step:
                continue
            wait = self.GUIDE_WAIT if kind == "tianyuan" else 0.0
            room["panel_time"] = posted
            room["pending"] = {"step": step, "command": command, "deadline": posted + window,
                               "after": min(agent.clock() + wait, posted + window - 2)}
        if changed:
            agent._save()
            if room.get("pending"):
                agent._spawn(self._when_due(room))

    async def _when_due(self, room: dict[str, Any]) -> None:
        order = room.get("pending")
        if order:
            await asyncio.sleep(max(0.0, order["after"] - self.agent.clock()))
            await self._act(room)

    async def _act(self, room: dict[str, Any]) -> None:
        """发这一步的指令；先记下已发再发，重启或重复推送都不会发两次。"""
        agent, order = self.agent, room.get("pending")
        if self.room is not room or not order or agent.clock() < order["after"]:
            return
        role, command = room["guide"].get("role"), order["command"]
        if order["step"].startswith("segment") and role:
            command = ".巡查 " + role
        room.pop("pending")
        room["acted"].append(order["step"])
        agent._save()
        name = exp.NAMES[room["kind"]]
        if agent.clock() >= order["deadline"]:
            agent.log(f"{name}：{command} 看到时已过限时，没有发")
            return
        try:
            await agent.port.send(room["chat"], command, reply_to=room["topic"] or None)
        except Exception as exc:  # noqa: BLE001 - 被限流、被禁言都不该让脚本退出
            agent.log(f"{name}：{command} 发送未确认（{type(exc).__name__}）")
            return
        agent.log(f"{name}：已发 {command}")

    # ---- 定时 --------------------------------------------------------------------------------
    async def tick(self) -> None:
        """补漏掉的推送、收尾过时的局；重启后也从这里接上。"""
        agent, room = self.agent, self.room
        if room is None:
            return
        if agent.clock() > room["expires"]:
            self._finish("没等到官方结算，结果未确认")
            return
        if agent.clock() - self.polled > self.HISTORY_GAP:
            self.polled = agent.clock()
            if room["kind"] == "tianyuan" and not room["guide"]:
                await self.catch_up()
            try:
                rows = await agent.port.recent(room["chat"], min_id=room["open_id"] - 1, limit=100)
            except Exception as exc:  # noqa: BLE001 - 这一轮翻不到，下一轮再翻
                agent.log(f"翻群历史失败：{type(exc).__name__}")
                return
            if self.room is room:
                self.read(rows)
        await self._act(room)

    async def catch_up(self) -> None:
        """刚启动、重连或推送断了：看看小群有没有还来得及跟的召集和分工。"""
        if not self.chat_id:
            return
        try:
            rows = await self.agent.port.recent(self.chat_id, min_id=0, limit=20)
        except Exception:  # noqa: BLE001 - 等下一次召集就是
            return
        for msg in sorted(rows, key=lambda m: m.id):
            self.hear(msg)

    def summary(self) -> str:
        if not (self.chat_id and self.agent.team["spirit_callers"]):
            return ""
        room = self.room
        return (f"；正在跟 {room['captain']} 的{exp.NAMES[room['kind']]}" if room
                else "；灵界三本：小群点到本号就自动跟")
