"""广寒界协同脚本的核心：一台机器只管自己一个号，和队友之间不传任何暗号。

灵界三本由小群点名触发，见 ``spirit.py``；下面说的都是广寒界。
召集卡、``.入界`` 回执、路段面板在群里人人可见；每台机器用同一份 ``games/guanghan.py`` 算出同一份分工，
各发各的 ``.探``。只听官方机器人的消息和名单里带队人的召集卡，队友或路人说的话一概不当指令。

本模块不碰 Telegram：收发消息由 ``port`` 提供（真实实现见 ``__main__.py``），方便把几台机器放在一起测。
"""
from __future__ import annotations

import asyncio
import base64
import json
import random
import re
import time
import zlib
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from ..games import guanghan as gh
from .spirit import SpiritRun

BEIJING = timezone(timedelta(hours=8))
CODE_PREFIX = "GH1-"             # 队伍口令的开头，换编码方式时才改


@dataclass
class Msg:
    id: int
    chat_id: int
    text: str
    sender_id: int = 0
    sender_username: str = ""
    is_official: bool = False
    forwarded: bool = False
    reply_to_msg_id: int | None = None
    top_id: int = 0              # 话题；不分话题的群是 0
    date: float = 0.0
    posted: float = 0.0          # 这一版内容贴出来的时刻（原地编辑过的按编辑时间）


def clean_name(value: object) -> str:
    return str(value or "").strip().lstrip("@").casefold()


def check_team(raw: dict[str, Any]) -> dict[str, Any]:
    """读队伍文件：统一用户名写法，缺了要紧的东西就说清楚。"""
    team = {
        "chats": [str(c).strip() for c in raw.get("chats") or [] if str(c).strip()],
        "topic_id": int(raw.get("topic_id") or 0),
        "official_bot_pattern": str(raw.get("official_bot_pattern") or ""),
        "official_ids": sorted({int(i) for i in raw.get("official_ids") or []}),
        "captains": list(dict.fromkeys(clean_name(n) for n in raw.get("captains") or [] if clean_name(n))),
        "members": list(dict.fromkeys(clean_name(n) for n in raw.get("members") or [] if clean_name(n))),
        "hub": list(dict.fromkeys(clean_name(n) for n in raw.get("hub") or [] if clean_name(n))),
        "summon_chat": str(raw.get("summon_chat") or "").strip(),    # 召集小群；空着就不跟灵界三本
        "spirit_callers": list(dict.fromkeys(clean_name(n) for n in raw.get("spirit_callers") or [] if clean_name(n))),
        "open_time": str(raw.get("open_time") or "15:20"),
        "cutoff_time": str(raw.get("cutoff_time") or "22:30"),
        "kick_strangers": bool(raw.get("kick_strangers", True)),
        "plan_version": int(raw.get("plan_version") or gh.PLAN_VERSION),
    }
    for key, what in (("chats", "游戏群 chats"), ("captains", "带队人 captains"), ("official_bot_pattern", "官方机器人 official_bot_pattern")):
        if not team[key]:
            raise ValueError(f"队伍文件缺少{what}")
    for key in ("open_time", "cutoff_time"):
        datetime.strptime(team[key], "%H:%M")
    if team["plan_version"] > gh.PLAN_VERSION:
        raise ValueError("脚本比队伍口令旧，先更新：sudo guanghan update")
    if team["plan_version"] < gh.PLAN_VERSION:
        raise ValueError("队伍口令比脚本旧，向发口令的人要一份新的，再运行：sudo guanghan team")
    return team


def decode_team(code: str) -> dict[str, Any]:
    """队伍口令 → 队伍文件。粘贴时混进的空格和换行不要紧，少了一截会报错。"""
    text = re.sub(r"\s+", "", code)
    if not text.startswith(CODE_PREFIX):
        raise ValueError(f"队伍口令是 {CODE_PREFIX} 开头的一长串，请整段复制")
    body = text[len(CODE_PREFIX):]
    try:
        unpacker = zlib.decompressobj()
        raw = unpacker.decompress(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)), 65536)
        if not unpacker.eof:
            raise ValueError
        team = json.loads(raw)
    except (ValueError, zlib.error):
        raise ValueError("队伍口令不完整，请整段复制再粘贴一次") from None
    if not isinstance(team, dict):
        raise ValueError("队伍口令不对，请向发口令的人重新要一份")
    return check_team(team)


class Agent:
    JOIN_DELAY = (0.5, 3.0)
    JOIN_YIELD = 4.0             # 本周去过一次的人晚几秒进，座位先让给还没去过的
    PICK_DELAY = (0.3, 1.5)
    REPLY_TIMEOUT = 20.0
    POLL = 0.3
    HISTORY_GAP = 8.0            # 一局里这么久没动静就翻一次群历史，防漏推送
    HUSH = 60.0                  # 没在打、群里又这么久一条消息都没有：推送多半断了，翻历史看有没有召集卡
    LATE = 15.0                  # 召集只剩这么久就不跟了
    RUN_MAX_SECONDS = 12 * 60.0
    PARTY_GAP = 15.0
    CAPTAIN_GAP = 25 * 60.0      # 有几位带队人时错开开局，免得把人分到两队
    BUSY_RETRY = 300.0
    PICK_MARGIN = 8.0
    MAX_FAILS = 3

    def __init__(self, team: dict[str, Any], me: str, port: Any, store: Any, *, log: Callable[[str], None] = print,
                 clock: Callable[[], float] = time.time) -> None:
        self.team, self.me, self.port, self.store = team, clean_name(me), port, store
        self.log, self.clock = log, clock
        self.chats: list[int] = list(port.chat_ids)
        self.state: dict[str, Any] = store.load() or {}
        self.run: dict[str, Any] | None = self.state.get("run")
        self.heard: deque[Msg] = deque(maxlen=600)
        self.seen: set[tuple[int, int, int]] = set()
        self.followed: set[tuple[int, int, int]] = set()
        self.handled: set[tuple[int, int]] = set()
        self._handled_order: deque[tuple[int, int]] = deque()
        self._take_locks: dict[tuple[int, int], asyncio.Lock] = {}
        self.tasks: set[asyncio.Task] = set()
        self.last_heard = 0.0                        # 这一局最近一次有动静
        self.last_any = clock()                      # 群里最近一次来消息
        self.declined: dict[str, float] = {}         # 带队人 -> 在这之前不再跟他的召集卡
        self.spirit = SpiritRun(self)

    # ---- 账本 ------------------------------------------------------------------------------
    @property
    def is_captain(self) -> bool:
        return self.me in self.team["captains"]

    def now(self) -> datetime:
        return datetime.fromtimestamp(self.clock(), BEIJING)

    def _week(self) -> dict[str, Any]:
        year, number, _ = self.now().isocalendar()
        key = f"{year}-W{number:02d}"
        if (self.state.get("week") or {}).get("key") != key:
            self.state["week"] = {"key": key, "used": 0, "full": False}
        return self.state["week"]

    def _day(self) -> dict[str, Any]:
        key = self.now().strftime("%Y-%m-%d")
        if (self.state.get("day") or {}).get("key") != key:
            self.state["day"] = {"key": key, "leads": 0, "fails": 0, "busy": 0, "done": "", "after": 0.0}
        return self.state["day"]

    def left(self) -> int:
        return max(0, gh.WEEKLY_REWARDS - int(self._week()["used"]))

    def _save(self) -> None:
        self.state["run"] = self.run
        self.store.save(self.state)

    def _spawn(self, coro: Any) -> None:
        task = asyncio.ensure_future(coro)
        self.tasks.add(task)
        task.add_done_callback(self._finished)

    def _finished(self, task: asyncio.Task) -> None:
        self.tasks.discard(task)
        if not task.cancelled() and task.exception() is not None:
            self.log(f"出错：{type(task.exception()).__name__}: {task.exception()}")

    # ---- 收消息 ------------------------------------------------------------------------------
    def feed(self, msg: Msg) -> None:
        """新消息、编辑过的消息、翻历史翻到的消息都从这里进来，重复的只看一次。"""
        if msg.chat_id == self.spirit.chat_id:
            self.spirit.hear(msg)
        if msg.chat_id not in self.chats or msg.forwarded:
            return
        key = (msg.chat_id, msg.id, hash(msg.text))
        self.last_any = self.clock()
        if key not in self.seen:
            if len(self.seen) > 5000:                # 常驻几周也不涨：只记得还在手边的那些
                self.seen = {(m.chat_id, m.id, hash(m.text)) for m in self.heard}
            self.seen.add(key)
            self.heard.append(msg)
        if not msg.is_official:
            return
        self.spirit.read([msg])
        run, card = self.run, gh.parse_open(msg.text)
        if (run is not None and card and card["leader"] == run["captain"] and msg.id > run["open_id"]
                and (run["segment"] or self.clock() - run["opened_at"] > run["gather_seconds"] + self.LATE)):
            self.log(f"{run['captain']} 又开了一局，上一局没看到结算，记未确认（已知得香 {run['incense']} 支）")
            self._end()                              # 一个人不会同时带两局；还在召集时不算，免得把入界回执当成新召集
            run = None
        if run is None:
            if card and self.clock() - msg.date < card["seconds"] - self.LATE:
                self._spawn(self._take_up(msg, card["leader"], card["seconds"]))
        elif (msg.chat_id == run["chat"] and msg.id >= run["open_id"] and key not in self.followed
              and gh.is_relevant(msg.text)):
            self.followed.add(key)
            self.last_heard = self.clock()
            self._follow(msg)

    async def _history(self, run: dict[str, Any], *, whole: bool = True) -> list[Msg]:
        """召集卡之后的群消息。``whole`` 从召集卡起顺着读：群里刷屏时最早的入界回执也不会漏，各台机器才认得出同一队人。"""
        try:
            return sorted(await self.port.recent(run["chat"], min_id=run["open_id"] - 1, limit=1000 if whole else 100,
                                                 oldest_first=whole), key=lambda m: m.id)
        except Exception as exc:  # noqa: BLE001 - 翻不到历史就先用收到过的
            self.log(f"翻群历史失败：{type(exc).__name__}")
            return [m for m in self.heard if m.chat_id == run["chat"] and m.id >= run["open_id"]]

    async def ask(self, chat_id: int, text: str, *, reply_to: int | None = None, timeout: float | None = None) -> Msg | None:
        """发一条指令，等官方直接回它；发不出去或没等到都回 None。"""
        try:
            sent = await self.port.send(chat_id, text, reply_to=reply_to)
        except Exception as exc:  # noqa: BLE001 - 被限流、被禁言都不该让脚本退出
            self.log(f"{text} 没发出去：{type(exc).__name__}: {exc}")
            return None
        end = self.clock() + (timeout or self.REPLY_TIMEOUT)
        while self.clock() < end:
            for msg in reversed(self.heard):
                if msg.is_official and msg.chat_id == chat_id and msg.reply_to_msg_id == sent:
                    return msg
            await asyncio.sleep(self.POLL)
        return None

    def _remember_handled(self, key: tuple[int, int]) -> None:
        if key in self.handled:
            return
        self.handled.add(key)
        self._handled_order.append(key)
        while len(self._handled_order) > 500:
            old = self._handled_order.popleft()
            self.handled.discard(old)

    # ---- 进队 --------------------------------------------------------------------------------
    async def _take_up(self, card: Msg, captain: str, seconds: int = gh.GATHER_SECONDS) -> None:
        ckey = (card.chat_id, card.id)
        if ckey in self.handled:
            return
        lock = self._take_locks.setdefault(ckey, asyncio.Lock())
        try:
            async with lock:
                if ckey in self.handled or self.run is not None:
                    return
                if not captain:                              # 召集卡没写用户名：看它回的是谁的 .广寒界
                    captain = await self._asker_of(card)
                if captain:
                    self._remember_handled(ckey)
                if self.run is not None or not captain or (captain != self.me and captain not in self.team["captains"]):
                    return
                if captain != self.me and self.clock() < self.declined.get(captain, 0.0):
                    return
                if captain != self.me and self.left() <= 0:
                    self.log(f"{captain} 开局了，本号本周有奖次数已用完，不去")
                    return
                self.run = {"chat": card.chat_id, "open_id": card.id, "call_id": int(card.reply_to_msg_id or 0),
                            "opened_at": card.date or self.clock(), "gather_seconds": seconds, "captain": captain,
                            "segment": 0, "chill": 0, "incense": 0, "gained": [], "roster": [], "kicked": [],
                            "asked": captain == self.me}
                self.followed.clear()
                self.last_heard = 0.0                        # 下一次 tick 就翻一遍历史，接上召集卡之后已经发生的事
        finally:
            if not lock.locked():
                self._take_locks.pop(ckey, None)
        if captain == self.me:
            self._day()["leads"] += 1
            self.log("本号开局，等队友入界")
        else:
            self._spawn(self._join(self.run))
        self._save()

    async def _asker_of(self, card: Msg) -> str:
        def find(rows: Any) -> str:
            return next((clean_name(m.sender_username) for m in rows
                         if m.chat_id == card.chat_id and m.id == card.reply_to_msg_id and not m.is_official), "")
        name = find(self.heard)
        if not name and card.reply_to_msg_id:
            try:
                name = find(await self.port.recent(card.chat_id, min_id=int(card.reply_to_msg_id) - 1, limit=50, oldest_first=True))
            except Exception:  # noqa: BLE001 - 查不到就不跟
                return ""
        return name

    async def _join(self, run: dict[str, Any]) -> None:
        await asyncio.sleep(random.uniform(*self.JOIN_DELAY) + self.JOIN_YIELD * int(self._week()["used"]))
        if self.run is not run or run["segment"]:
            return
        run["asked"] = True
        self._save()
        reply = await self.ask(run["chat"], ".入界")
        if self.run is not run:
            return
        if reply is None:
            self.log("已发 .入界，没等到回执，看面板再说")
        elif gh.parse_join(reply.text) or gh.parse_segment(reply.text):
            self.log(f"已随 {run['captain']} 入界")
        else:
            refusal = gh.parse_refusal(reply.text)
            if refusal is None:                      # 认不出的回执：可能已经进了，按在队里算
                self.log(f"没认出入界回执：{gh.body_of(reply.text)[:80]}")
                return
            if refusal["reason"] == "weekly_capped":
                self._week()["used"] = gh.WEEKLY_REWARDS
            self.log(f"没能入界：{refusal['text']}")
            self.declined[run["captain"]] = run["opened_at"] + run["gather_seconds"]
            self._end()

    def _end(self) -> None:
        self.run = None
        self._save()

    # ---- 跟局 --------------------------------------------------------------------------------
    def _follow(self, msg: Msg) -> None:
        run, text = self.run, msg.text
        names = gh.names_in(gh.body_of(text))
        ours = {run["captain"], self.me, *run["roster"]}
        settled = gh.parse_settled(text)
        if settled is not None:
            listed = {*settled["rewarded"], *settled["capped"]}
            if (listed or names) and not ours & (listed or set(names)):
                return                               # 别队的结算
            gh.note_progress(run, text)
            self._settle(settled)
            return
        if not run["segment"] and run["captain"] == self.me and self.team["kick_strangers"] and gh.parse_join(text):
            self._spawn(self._screen(run))
        if names and not ours & set(names):
            return                                   # 别队的进度或面板
        segment = gh.parse_segment(text)
        gh.note_progress(run, text)
        if segment is not None:
            number = segment["number"] or run["segment"] + 1
            if number > run["segment"]:              # 先落盘再发：重启或重复推送都不会选两次
                run["segment"] = number
                self._spawn(self._move(run, msg, segment, number, names, run["chill"]))
        elif gh.is_our_disband(msg, run, ours):
            self.log("这一局散了")
            if run["captain"] == self.me:            # 没打成不算带队一次；连着散就别再开了
                day = self._day()
                day["leads"], day["fails"] = max(0, day["leads"] - 1), day["fails"] + 1
                day["after"] = self.clock() + self.BUSY_RETRY
                if day["fails"] >= self.MAX_FAILS:
                    day["done"] = "开了几次都没出发"
            self.run = None
        self._save()

    async def _move(self, run: dict[str, Any], board: Msg, segment: dict[str, Any], number: int, names: list[str],
                    chill: int) -> None:
        if not run["roster"]:
            run["roster"] = gh.party_roster(await self._history(run), open_id=run["open_id"], captain=run["captain"], named=names)
        roster = {*run["roster"], *names}
        if self.me not in roster and (not run["asked"] or len(roster) >= gh.MAX_PARTY):
            self.log("这一队已经出发，本号没赶上")
            if self.run is run:
                self._end()
            return
        run["roster"] = sorted({*roster, self.me})
        self._save()
        site = gh.plan_moves(run["roster"], segment, number=number, chill=chill).get(self.me)
        cutoff = (board.posted or board.date) + segment["seconds"]
        if not site:
            self.log(f"第 {number} 段没认出去处，没有选：{gh.body_of(board.text)[:160]}")
            return
        if self.clock() >= cutoff:
            self.log(f"第 {number} 段看到时已过限时，没有选")
            return
        await asyncio.sleep(random.uniform(*self.PICK_DELAY))
        if self.run is not run or run["segment"] != number:
            return
        self.log(f"第 {number} 段：{len(run['roster'])} 人，本号去 {site}")
        reply = await self.ask(run["chat"], f".探 {site}")
        # 别人的 .探 有回执、自己的没有，才是真漏了；都没有说明官方不逐条回
        if (reply is None and self.run is run and run["segment"] == number and self.clock() < cutoff - self.PICK_MARGIN
                and self._others_answered(board)):
            await self.ask(run["chat"], f".探 {site}")

    def _others_answered(self, board: Msg) -> bool:
        picks = {m.id for m in self.heard if not m.is_official and m.id > board.id and gh.body_of(m.text).startswith(".探 ")}
        return any(m.is_official and m.reply_to_msg_id in picks for m in self.heard)

    async def _screen(self, run: dict[str, Any]) -> None:
        """带队人请离名单外的人：占座位，乱走妖兽巢还给全队加寒气。"""
        rows = await self._history(run)
        seated = {m.reply_to_msg_id for m in rows if m.is_official and gh.parse_join(m.text)}
        allowed = {*self.team["members"], *self.team["captains"], self.me}
        for command in rows:
            name = clean_name(command.sender_username)
            if (command.is_official or command.id not in seated or gh.body_of(command.text) != ".入界"
                    or name in allowed or command.sender_id in run["kicked"] or run["segment"] or self.run is not run):
                continue
            run["kicked"].append(command.sender_id)
            self._save()
            reply = await self.ask(run["chat"], f".请离 @{name}" if name else ".请离", reply_to=command.id)
            done = reply is not None and gh.kicked_ok(reply.text)
            self.log(f"{'已请离' if done else '没请离成'} {'@' + name if name else '没有用户名的外人'}")

    def _settle(self, settled: dict[str, Any]) -> None:
        run, week = self.run, self._week()
        if self.me in settled["capped"]:
            week["used"] = gh.WEEKLY_REWARDS
        elif self.me in settled["rewarded"]:
            week["used"] = min(gh.WEEKLY_REWARDS, int(week["used"]) + 1)
        if self.me == run["captain"] and settled.get("held") == gh.INCENSE_LIMIT:
            week["full"] = True
        if self.me not in settled["rewarded"] and self.me not in settled["capped"]:
            self.log("本号修为奖励未确认，周次不作推算")
        self._day()["after"] = self.clock() + self.PARTY_GAP
        self.log(f"结算：{run['captain']} 一行 {len(run['roster'])} 人得香 {run['incense']} 支"
                 + ("，寒气满被逼出界" if settled["evicted"] else "") + f"；本号本周有奖已用 {week['used']}/{gh.WEEKLY_REWARDS}")
        self._end()

    # ---- 定时 --------------------------------------------------------------------------------
    async def tick(self) -> None:
        """每隔一两秒叫一次：补漏掉的推送、收尾过时的局、到点开局。"""
        await self.spirit.tick()
        run = self.run
        if run is not None:
            if self.clock() - run["opened_at"] > max(self.RUN_MAX_SECONDS, run["gather_seconds"] + 6 * gh.SEGMENT_SECONDS):
                self.log(f"这一局没等到结算，记未确认（已知得香 {run['incense']} 支）")
                self._end()
            elif self.clock() - self.last_heard > self.HISTORY_GAP:
                whole, self.last_heard = not self.last_heard, self.clock()
                for msg in await self._history(run, whole=whole):
                    self.feed(msg)
            return
        if self.clock() - self.last_any > self.HUSH:
            self.last_any = self.clock()
            await self.catch_up()
        if self.run is None and self.is_captain and not self.spirit.busy:
            await self._maybe_open()

    async def catch_up(self) -> None:
        """刚启动、刚重连或推送断了：看看几分钟内有没有还来得及跟的召集卡。"""
        for chat_id in self.chats if self.run is None else ():
            try:
                rows = await self.port.recent(chat_id, min_id=0, limit=60)
            except Exception:  # noqa: BLE001 - 等下一张卡就是
                continue
            for msg in sorted(rows, key=lambda m: m.id):
                self.feed(msg)
        await self.spirit.catch_up()

    async def _maybe_open(self) -> None:
        day, week, now = self._day(), self._week(), self.now()
        open_h, open_m = (int(x) for x in self.team["open_time"].split(":")[:2])
        cut_h, cut_m = (int(x) for x in self.team["cutoff_time"].split(":")[:2])
        open_at = now.replace(hour=open_h, minute=open_m, second=0, microsecond=0) + timedelta(
            seconds=self.CAPTAIN_GAP * self.team["captains"].index(self.me)
        )
        cutoff_at = now.replace(hour=cut_h, minute=cut_m, second=0, microsecond=0)
        if (day["done"] or week["full"] or self.left() <= 0 or day["leads"] >= gh.DAILY_LEADS or self.clock() < day["after"]
                or now < open_at or now >= cutoff_at
                or gh.quiet_wait_seconds(now) is not None):
            return
        day["after"] = self.clock() + self.BUSY_RETRY
        self._save()
        chat_id, started = self.chats[day["busy"] % len(self.chats)], self.clock()
        reply = await self.ask(chat_id, ".广寒界")
        if self.run is not None:                     # 召集卡已经从消息流里接上了
            return
        if reply is None:                            # 召集卡也许单独贴在群里
            reply = next((m for m in self.heard if m.is_official and m.chat_id == chat_id and m.date >= started - 5
                          and (gh.parse_open(m.text) or {}).get("leader") == self.me), None)
        if reply is not None and (parsed := gh.parse_open(reply.text)):
            await self._take_up(reply, self.me, parsed["seconds"])
            return
        self._refused(gh.parse_refusal(reply.text) if reply else None, gh.body_of(reply.text)[:80] if reply else "没有回执")

    def _refused(self, refusal: dict[str, Any] | None, text: str) -> None:
        day, week = self._day(), self._week()
        reason = (refusal or {}).get("reason")
        self.log(f"没开成：{text}")
        if reason == "weekly_capped":
            week["used"] = gh.WEEKLY_REWARDS
        elif reason == "incense_full":
            week["full"] = True
        elif reason in ("lead_capped", "daily_join_capped", "realm", "same_soul"):
            day["done"] = text
        elif reason in ("busy", "started", "full"):
            day["busy"] += 1                         # 两个群轮着试；都试过一遍才等官方说的冷却
            waited = float((refusal or {}).get("seconds") or self.BUSY_RETRY)
            day["after"] = self.clock() + (5.0 if day["busy"] % len(self.chats) else max(60.0, waited))
        else:
            day["fails"] += 1
            if day["fails"] >= self.MAX_FAILS:
                day["done"] = text
        self._save()

    def summary(self) -> str:
        week, day = self._week(), self._day()
        role = "带队" if self.is_captain else "同行"
        doing = (f"正在打 {self.run['captain']} 的局，第 {self.run['segment']}/{gh.SEGMENTS} 段" if self.run else
                 f"每天 {self.team['open_time']} 自动开局" if self.is_captain else f"等 {'、'.join(self.team['captains'])} 开局")
        extra = "；香已满 3 支" if week["full"] else f"；今天不再开局（{day['done']}）" if day["done"] else ""
        return f"@{self.me}（{role}）：{doing}；本周有奖已用 {week['used']}/{gh.WEEKLY_REWARDS}{extra}{self.spirit.summary()}"
