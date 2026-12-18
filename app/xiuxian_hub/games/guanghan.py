"""广寒界·寻香：官方消息解析、按线索选去处、排队伍（纯函数）。

规则取自官方指南 `.广寒界帮助`（2026-12-16 版）：三段路，每段三个去处——一处冰里封着香、一处是冰魄妖兽的巢、
一处是空的；每段先给两条真话，只有「某处闻不到香气」「某处没有爪印」两种。多人同行时香那一处要去够两人，
单人独行一人也能破冰；去了妖兽巢的每人让全队寒气 +1，满 4 全队出界、带着已有的香走。

面板按每条线索的地名与判断解析，兼容地名后用逗号隔开判断的版式。

本模块同时装进寶典和队友各自 VPS 上的协同脚本（``xiuxian_hub/squad``）：大家看同一条路段面板，用 ``party_roster`` +
``plan_moves`` 各自算出同一份分工。改动这两个函数或 ``choose_sites`` 的结果就要升 ``PLAN_VERSION``，并让全队一起更新。
"""
from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from functools import lru_cache
from typing import Any
from ..core.parsing import parse_cooldown_seconds, plain

MAX_PARTY = 5
SEGMENTS = 3
CHILL_LIMIT = 4
INCENSE_LIMIT = 3                 # 带队的人最多带 3 支
WEEKLY_REWARDS = 2                # 每个主魂每周前 2 次有奖，打满不可再开局或加入
DAILY_LEADS = 2                   # 每人每天最多带队 2 次
GATHER_SECONDS = 180
SEGMENT_SECONDS = 90
PLAN_VERSION = 1                  # 分工算法的版本：同队各台机器必须一致
RUN_LEAD_MINUTES = 10             # 一局约 8 分钟：离让路时段不到这么久就不开
# 北京时间的让路时段（分钟，跨零点的写成两段）：零点垂钓、10:00 抢开本、青元子 / 灵眼秘窟，以及每 3 小时的观星窗
QUIET_SPANS: tuple[tuple[int, int], ...] = (
    (-10, 41), (23 * 60 + 50, 24 * 60 + 41), (9 * 60 + 55, 10 * 60 + 13), (13 * 60 + 15, 14 * 60 + 11),
    *((hour * 60 - 9, hour * 60 + 7) for hour in range(0, 25, 3)),
)


def quiet_wait_seconds(now: Any, lead_minutes: int = RUN_LEAD_MINUTES) -> float | None:
    """现在开一局会不会撞上让路时段；会就回还要等多少秒，不会回 None。"""
    minute = now.hour * 60 + now.minute
    for start, end in QUIET_SPANS:
        if start < minute + lead_minutes and minute < end:
            return max(30.0, (end - minute) * 60 - now.second)
    return None


_DIGITS = {"一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5}


def _num(token: str) -> int:
    return _DIGITS.get(token) or int(token)


# 一种「世界」= (香在第几处, 巢在第几处)。三处按下标 0 / 1 / 2 表示。
World = tuple[int, int]
_ALL_WORLDS: tuple[World, ...] = tuple((i, j) for i in range(3) for j in range(3) if i != j)
# 后面几段会遇到什么线索：官方只说「过半的路段能推出唯一去处」，其余按两条真话等概率抽取折算。
_FUTURE: tuple[tuple[float, tuple[World, ...]], ...] = (
    (0.5, ((0, 1), (0, 2))),                    # 两处没香 → 香的位置唯一
    (0.1, ((0, 2), (1, 2))),                    # 两处没爪印 → 巢的位置唯一
    (0.1, ((0, 1), (1, 0))),                    # 同一处既没香也没爪印 → 空处唯一
    (0.3, ((1, 0), (1, 2), (2, 0))),            # 一处没香、另一处没爪印
)
_CHILL_COST = 0.02                # 期望得香相同时少挨寒气
_EVICT_COST = 0.3                 # 出界会丢掉后面的路段，另加一点代价（这一段的香按没带走算）


def worlds_for(sites: Sequence[str | None], no_scent: Iterable[str], no_claw: Iterable[str]) -> tuple[World, ...]:
    """两条真话之后还剩哪些可能；线索互相矛盾（多半是没认对字）时当作什么都不知道。"""
    scentless, clawless = set(no_scent), set(no_claw)
    left = tuple((i, j) for i, j in _ALL_WORLDS if sites[i] not in scentless and sites[j] not in clawless)
    return left or _ALL_WORLDS


@lru_cache(maxsize=4096)
def _future(crew: int, chill: int, left: int, room: int) -> float:
    if left <= 0:
        return 0.0
    return sum(p * _best_split(worlds, (True, True, True), crew, chill, left, room)[0] for p, worlds in _FUTURE)


@lru_cache(maxsize=4096)
def _best_split(worlds: tuple[World, ...], named: tuple[bool, bool, bool], crew: int, chill: int, left: int,
                room: int) -> tuple[float, tuple[int, int, int]]:
    """这一段 ``crew`` 个自家人怎么分到三处，期望得香最多；返回 (分数, 每处人数)。"""
    need = 1 if crew == 1 else 2
    odds = [sum(1 for i, _ in worlds if i == site) / len(worlds) for site in range(3)]
    best: tuple[float, float, tuple[int, int, int]] | None = None
    for a in range(crew + 1):
        for b in range(crew - a + 1):
            split = (a, b, crew - a - b)
            if any(count and not ok for count, ok in zip(split, named)):
                continue
            total = 0.0
            for incense, lair in worlds:
                after = chill + split[lair]
                if after >= CHILL_LIMIT:
                    total -= _EVICT_COST
                    continue
                gain = 1 if room > 0 and split[incense] >= need else 0
                total += gain - _CHILL_COST * split[lair] + _future(crew, after, left - 1, room - gain)
            # 分数一样时把多余的人放到最可能有香的那处：有人没发出去也还凑得够两人
            lean = sum(count * odd for count, odd in zip(split, odds))
            rank = (round(total / len(worlds), 9), round(lean, 9), split)
            if best is None or rank > best:
                best = rank
    assert best is not None
    return best[0], best[2]


def choose_sites(sites: Sequence[str | None], no_scent: Iterable[str], no_claw: Iterable[str], *, crew: int,
                 chill: int = 0, left: int = 1, room: int = INCENSE_LIMIT) -> list[str]:
    """``crew`` 个自家人各去哪一处，最可能有香的一处排在最前。

    ``sites`` 不足三处时缺的当作「有这么一处但叫不出名字」，不会派人去。``left`` 含当前这一段。
    """
    if crew <= 0 or not any(sites):
        return []
    padded = (list(sites) + [None, None, None])[:3]
    worlds = worlds_for(padded, no_scent, no_claw)
    named = (bool(padded[0]), bool(padded[1]), bool(padded[2]))
    _, split = _best_split(worlds, named, min(crew, MAX_PARTY), max(0, min(chill, CHILL_LIMIT - 1)),
                           max(1, min(left, SEGMENTS)), max(0, min(room, INCENSE_LIMIT)))
    order = sorted(range(3), key=lambda s: (-sum(1 for i, _ in worlds if i == s), s))
    return [str(padded[s]) for s in order for _ in range(split[s])]


def party_roster(rows: Iterable[Any], *, open_id: int, captain: str, named: Iterable[str] = ()) -> list[str]:
    """这一局都有谁（小写用户名，排好序）：带队人 + 群里 ``.入界`` 得到官方回执的人 + 面板点到名的人 − 被请离的人。

    ``rows`` 是召集卡之后的群消息。只看群里人人可见的东西，所以每台机器得到同一份名单。
    """
    ordered = sorted((m for m in rows if int(m.id) > open_id and not m.forwarded), key=lambda m: int(m.id))
    commands = {int(m.id): m for m in ordered if not m.is_official}
    seated: dict[str, bool] = {}
    for message in ordered:
        if not message.is_official:
            continue
        asked = commands.get(int(message.reply_to_msg_id or 0))
        command = body_of(asked.text) if asked is not None else ""
        if command.startswith(".请离"):
            if kicked_ok(message.text):
                seated.update({name: False for name in names_in(command) + names_in(body_of(message.text)) if name != captain})
            continue
        joined = parse_join(message.text)
        if not joined:
            continue
        seated.update({name: True for name in joined["names"]})
        if command == ".入界" and asked.sender_username:
            seated[str(asked.sender_username).lstrip("@").casefold()] = True
    seated.update({str(name).lstrip("@").casefold(): True for name in (captain, *named) if name})
    return sorted(name for name, present in seated.items() if present)


def plan_moves(roster: Iterable[str], segment: dict[str, Any], *, number: int, chill: int = 0) -> dict[str, str]:
    """这一段每个人去哪一处。只取决于名单和面板：同一条面板在谁的机器上算都一样。"""
    order = sorted({str(name).lstrip("@").casefold() for name in roster if name})[:MAX_PARTY]
    picks = choose_sites(segment["sites"], segment["no_scent"], segment["no_claw"], crew=len(order), chill=chill,
                         left=SEGMENTS - number + 1)
    return dict(zip(order, picks))


def spread_moves(roster: Iterable[str], sites: Sequence[str]) -> dict[str, str]:
    """零香分路只支持 2–3 人，按固定名单一人一处。不会回退到多人同路的寻香策略。"""
    names = sorted({name.lstrip("@").casefold() for name in roster if name})
    if not 2 <= len(names) <= 3 or len(sites) != 3 or len(set(sites)) != 3:
        return {}
    if not all(site and re.fullmatch(r"[一-鿿]{1,10}", site) for site in sites):
        return {}
    return dict(zip(names, sites))


_LABEL = r"[^\s@｜|()（）<>`、，,：:；;…]{1,64}"
_MENTION = re.compile(r"@(" + _LABEL + r")")
_RELEVANT = re.compile(r"广寒|冰香|寒气|冰魄|闻不到|爪印|入界|出界|站到了?界门前")
_TITLE = re.compile(r"^(?:@\S+\s+)*[^\s【】@]{0,4}【[^】\n]+】")
_HELP = re.compile(r"一共三段路|线索只有两种|帮助】")
_OPEN = re.compile(r"【广寒界[^】]*】")
_SEGMENT = re.compile(r"第\s*([一二三1-3])\s*(?:/\s*[三3]\s*)?段|(?<!\d)([1-3])\s*/\s*3\s*段")
_CLUE = re.compile(r"(?P<scent>[闻嗅]不[到见着][^，。；;！!\n]{0,6}香气?|(?:没有|没|并无|毫无|全无|不见|未见|无)[^，。；;！!、\n]{0,4}香气)"
                   r"|(?P<claw>(?:没有|没|并无|毫无|全无|不见|未见|无)[^，。；;！!、\n]{0,6}爪[印痕])")
_WINDOW = re.compile(r"(?:(\d+)\s*(?:分钟|分(?=\s*\d+\s*秒))(?:\s*(\d+)\s*秒)?|(\d+)\s*秒)")
_COUNT = re.compile(r"[（(]\s*(\d)\s*/\s*5[^）)\n]*[）)]")
_CHILL = (re.compile(r"寒气[^\d+＋\n]{0,8}(\d)\s*/\s*4"), re.compile(r"寒气[^\d+＋满/\n]{0,6}(\d)(?!\s*/)"))
_FOUND = re.compile(r"(?:寻得|已得香)\s*(?:了?黑幽冰香\s*)?([0-3一二三两])(?:\s*支|(?=\s|$))")
_RECEIPT = re.compile(r"收下\s*([0-3一二三两])\s*支\s*[（(]\s*现有\s*([0-3])\s*/\s*3\s*[）)]")
_INCENSE_TOTAL = re.compile(
    r"(?:已得|共得|已有|累计|合计|总共|带着|带回|带出|携)[^\d\n，。]{0,10}?(?:香[^\d\n，。]{0,4}(\d|[一两二三])\s*支"
    r"|(\d|[一两二三])\s*支[^\n，。]{0,6}香|香[^\d\n，。]{0,3}[x×*]\s*(\d))")
_INCENSE_GAIN = re.compile(r"(?:得|获|取出|采得)[^\d\n，。]{0,10}香[^\d\n，。]{0,3}(?:一|1)\s*支|(?:得|获)[^\d\n，。]{0,4}(?:一|1)\s*支[^\n，。]{0,6}香")
_REWARD = re.compile(r"@(" + _LABEL + r")[^\n@]{0,48}?修为\s*[+＋]\s*[1-9]")
_REWARD_PLAIN = re.compile(r"^[\s•\-*·]*([a-zA-Z0-9_]{3,32})(?=[\s：:|｜])[^\n]*?修为\s*[+＋]\s*[1-9]", re.M)
_CAPPED_LINE = re.compile(r"@(" + _LABEL + r")[^\n@]{0,48}?(?:次数|有奖|本周)[^\n@]{0,24}(?:已满|用完|打满|领满|用尽)")
_CAPPED_PLAIN = re.compile(
    r"^[\s•\-*·]*([a-zA-Z0-9_]{3,32})(?=[\s：:|｜])[^\n]*?(?:次数|有奖|本周)[^\n]{0,24}(?:已满|用完|打满|领满|用尽)", re.M)
_END = re.compile(r"【广寒界(?:·寻香)?】\s*出界(?:[。！!，\s]|$)|逼出(?:了)?(?:界|广寒)|(?:走出|离开|退出)(?:了)?广寒|出界而归|寻香(?:已?(?:结束|完成|收尾)|而归|归来|已毕)"
                  r"|共得黑幽冰香|共寻得|已安全退出广寒界|本次寻香结束|满载而归|空手而归|三段(?:路)?(?:已|都)?(?:走完|走尽|已尽)")
_DISBAND = re.compile(r"散了|解散|流局|取消|无人同行|无人应召|未成行|人数不足[^\n]{0,8}散")
_JOINED = re.compile(r"站到了?界门前|跟上了|随[^\n]{0,12}入界|已?(?:成功)?(?:入界|入队|加入)|已在(?:队|界)|已经在(?:队|界)")
_NOT_JOINED = re.compile(r"无法|不能|不可|不得|未能|请离|踢出|移出|来晚|来迟|(?:队伍?|人数?|席位?)已满(?![五5])|境界(?:尚|还|仍)?(?:不足|不够|不符|过低|未)")
_KICKED = re.compile(r"已将|请离了|已请离|已被请离|请离成功|移出|踢出|请出了|离开(?:队伍|本队|小队)")
_NOT_KICKED = re.compile(r"找不到|未找到|不在队|未加入|(?:无法|不能|不可|无需)请离|请离(?:失败|无效)|只有|仅队长|不是队长|没有权限|无权|已(?:经)?(?:出发|开始|进入)|用法|格式")
_RULE_HINT_RE = re.compile(
    r"[（(][^）)\n]*(?:炼虚初期以上|满\s*[45]\s*人)[^）)\n]*[）)]"
    r"|(?:真·)?炼虚初期以上|1\s*[–\-~]\s*5\s*人|满\s*[45]\s*人[^\n。；;]*(?:立即)?出发"
    r"|寒气[^\n。；;]*满\s*4[^\n。；;]*(?:出界|离开)"
)
_REFUSALS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("incense_full", re.compile(r"香[^\n，。]{0,10}(?:已满|带满|够了|满\s*3)|(?:已有|已带|带着|带了)[^\n，。]{0,8}3\s*支|最多(?:只能)?带\s*3\s*支")),
    ("weekly_capped", re.compile(r"本周[^\n]{0,24}(?:已满|用完|打满|用尽|达上限)|打满不可再|有奖(?:次数)?已(?:满|用完|用尽)")),
    ("lead_capped", re.compile(r"(?:今日|今天|每天|每日|本日)[^\n]{0,24}(?:带队|发起|召集|次)[^\n]{0,12}(?:已满|用完|上限|用尽|最多|2\s*/\s*2)"
                               r"|(?:今日|今天)[^\n]{0,8}已(?:经)?带队\s*2\s*次")),
    ("daily_join_capped", re.compile(r"(?:今日|今天|每天|每日|本日)[^\n]{0,24}(?:同行|入界|加入|参加)[^\n]{0,12}(?:已满|用完|上限|用尽|最多)")),
    ("full", re.compile(r"队伍?已满|人(?:数)?已满|席位?已满|满员|5\s*/\s*5")),
    ("busy", re.compile(r"进行中|正在(?:寻香|召集|界中)|已有[^\n]{0,14}(?:队|局|召集)|有人在召集|还没(?:结束|散)|尚未结束|冷却|间隔|稍后|片刻")),
    ("started", re.compile(r"没有人在召集|已(?:经)?(?:出发|启程|开始)|来晚|来迟")),
    ("realm", re.compile(r"境界(?:尚|还|仍)?(?:不足|不够|不符|过低|未到|未达|未及)|半步炼虚|(?:需|须|要)[^\n]{0,10}(?:炼虚|合体)|炼虚[^\n]{0,10}(?:方可|才能|才可|以上)")),
    ("same_soul", re.compile(r"同一?主魂|不同主魂|马甲")),
)


def body_of(text: object) -> str:
    return plain(text).strip()


def names_in(text: str) -> list[str]:
    """消息里 @ 到的用户名（小写，按出现次序去重）。"""
    return list(dict.fromkeys(name.casefold() for name in _MENTION.findall(text)))


# 规则说明讲的是「谁都一样」的条件；写着「你 / 已经 / 不足」的才是「这次不行」
_RULE_CLAUSE = re.compile(
    r"每(?:个|位|名)?(?:主魂|人)|打满不可再|不同主魂|(?:须|需|要)[^\n]{0,10}(?:炼虚|合体)|(?:炼虚|合体)[^\n]{0,10}(?:以上|方可|才能|才可)"
    r"|最多|稍后[^\n]{0,6}(?:出发|启程|动身)|满员[^\n]{0,6}(?:即|就|自动|立即)")
_STATE_CLAUSE = re.compile(r"你|已|不足|不够|不符|过低|未[到达及]|尚|无法|进行中")
_CALLING = re.compile(r"\d+\s*(?:秒|分钟|分)\s*(?:内|后)|召集|集结|招募")
_JOINED_FIRM = re.compile(r"站到了?界门前|跟上了|随[^\n]{0,12}入界|(?:已|成功)(?:成功)?(?:入界|入队|加入)|已(?:经)?在(?:队|界)")


def _without_rules(body: str) -> str:
    """去掉顺带写上的规则说明，只留讲这一次的句子。"""
    clauses = re.split(r"[，,。；;！!？?\n（）()]+", body)
    return "，".join(c for c in clauses if c.strip() and (not _RULE_CLAUSE.search(c) or _STATE_CLAUSE.search(c)))


def _other_game(body: str) -> bool:
    """标题写着别的副本（【冥河之地】【猎妖船】…），通篇没提广寒界。"""
    return bool(_TITLE.match(body)) and "广寒" not in body


def is_relevant(text: object) -> bool:
    """可能属于广寒界的官方消息；帮助文字和别的副本的散队通知不算。"""
    body = body_of(text)
    if _HELP.search(body):
        return False
    return bool(_RELEVANT.search(body)) or (bool(_DISBAND.search(body)) and not _other_game(body))


def _parse_window_seconds(body: str, default: int) -> int:
    head = _without_rules(body) or body
    hits = _WINDOW.findall(head) or _WINDOW.findall(body)
    if not hits:
        return default
    mins, secs_after, secs_only = hits[0]
    if secs_only:
        return max(15, int(secs_only))
    return max(15, int(mins or 0) * 60 + int(secs_after or 0))


def parse_open(text: object) -> dict[str, Any] | None:
    """``.广寒界`` 的召集卡：带队人与集结秒数。"""
    body = body_of(text)
    if (_HELP.search(body) or not _OPEN.search(body) or ".入界" not in body
            or _CLUE.search(body) or _DISBAND.search(body)):
        return None
    # 召集卡常附规则（不同主魂、每周前 2 次有奖…），字面上会撞上拒绝词：去掉规则还像拒绝，才是被拒
    if parse_refusal(body) and (parse_refusal(_without_rules(body)) or not _CALLING.search(body)):
        return None
    # 说明里的「.请离 @道友」不是带队人。
    names = names_in(body.split(".入界", 1)[0])
    return {"leader": names[0] if names else "", "seconds": _parse_window_seconds(body, GATHER_SECONDS)}


def parse_join(text: object) -> dict[str, Any] | None:
    """``.入界`` 的成功回执：点到的人和队内人数（没写就是 None）。"""
    body = body_of(text)
    count = _COUNT.search(body)
    if (_HELP.search(body) or _REWARD.search(body) or _REWARD_PLAIN.search(body)
            or _NOT_JOINED.search(body) or _DISBAND.search(body) or parse_open(body)):
        return None
    joined = bool(_JOINED.search(body))

    def refused(part: str) -> bool:
        refusal = parse_refusal(part)
        return bool(refusal) and not (joined and refusal["reason"] == "full")

    if refused(body):                            # 写明人数又说已入界的，「稍后出发」「不同主魂可加入」只是顺带一提
        rest = _without_rules(body)
        if refused(rest) or not count or not _JOINED_FIRM.search(rest):
            return None
    if not count and not joined:
        return None
    return {"names": names_in(body), "count": int(count[1]) if count else None}


def parse_refusal(text: object) -> dict[str, Any] | None:
    """开局或入界被拒的原因；先剥掉规则提示再识别，没认出原因回 None。"""
    body = _RULE_HINT_RE.sub(" ", body_of(text)).strip()
    if not body:
        return None
    for reason, pattern in _REFUSALS:
        if pattern.search(body):
            return {"reason": reason, "seconds": parse_cooldown_seconds(body) if reason == "busy" else None,
                    "text": body.splitlines()[0][:80]}
    return None


def _subject(fragment: str) -> str:
    """线索句里的地名：「线索一：冰谷」→ 冰谷。"""
    cleaned = re.sub(r"@[a-zA-Z0-9_]+", "", fragment)
    parts = [p for p in re.split(r"[\s：:、，,·•「」『』【】（）()\"“”\-—]+", cleaned) if p]
    name = re.sub(r"(?:那一?边|那一?处|一带|附近|方向|处|里|中)$", "", parts[-1]) if parts else ""
    return name if 1 <= len(name) <= 10 and name not in {"某", "某处", "线索", "提示"} else ""


def _listed_sites(tail: str, subjects: set[str]) -> list[str]:
    """面板里列出的三个去处：一行恰好三个短地名，或三条 ``.探 地名``。"""
    for line in tail.splitlines():
        if _CLUE.search(line):
            continue
        listing = re.sub(r"[（(][^）)]*[）)]", "", line).replace(".探", " ")
        listing = re.sub(r"^[\s•\-*·]*(?:可选)?(?:去处|地点|路线)[：:\s]+", "", listing)
        if "：" in listing or ":" in listing:
            listing = re.split(r"[：:]", listing, maxsplit=1)[-1]
        tokens = [t for t in re.split(r"[\s/／|｜、，,·•]+", listing) if t]
        if (len(tokens) == 3 and len(set(tokens)) == 3 and subjects <= set(tokens)
                and all(re.fullmatch(r"[一-鿿]{1,10}", t) for t in tokens)):
            return tokens
    picks = [p for p in re.findall(r"\.探\s*([一-鿿]{1,10})", tail) if p not in {"地名", "去处"}]
    return list(dict.fromkeys(picks))


def parse_segment(text: object) -> dict[str, Any] | None:
    """一段路的面板：第几段、三个去处、两条线索、限时。没有线索的消息不是路段面板。"""
    body = body_of(text)
    if _HELP.search(body):
        return None
    headers = list(_SEGMENT.finditer(body))
    tail, number = body, None
    for header in reversed(headers):              # 上一段结果和下一段线索可能写在同一条里：取带线索的最后一段
        if _CLUE.search(body[header.start():]):
            tail, number = body[header.start():], _num(header[1] or header[2])
            break
    found: list[tuple[str, str]] = []             # (线索种类, 线索句里地名那一截)
    # 「雪林一带，闻不到一丝香气」必须视作同一条线索；同行多句由判定词分隔。
    for clause in re.split(r"[。；;！!\n]", tail):
        start = 0
        for clue in _CLUE.finditer(clause):
            found.append(("scent" if clue["scent"] else "claw", clause[start:clue.start()]))
            start = clue.end()
    if not found:
        return None
    subjects = {name for _, fragment in found if (name := _subject(fragment))}
    listed = _listed_sites(tail, subjects)
    # 官方面板列出的选项优先，避免把「雪地上干干净净」一类修饰语当成地名。
    if len(listed) != 3:
        explicit = _listed_sites(tail, set())
        if len(explicit) == 3 and all(any(site in frag for site in explicit) for _, frag in found):
            listed = explicit
    sites = listed if len(listed) == 3 else list(dict.fromkeys([*listed, *sorted(subjects)]))
    if len(sites) > 3:
        sites = sorted(subjects)[:3]
    clues: dict[str, list[str]] = {"scent": [], "claw": []}
    for kind, fragment in found:
        named = [site for site in sites if site in fragment]
        clues[kind] += [site for site in named if site not in clues[kind]]
    seconds = _parse_window_seconds(tail, SEGMENT_SECONDS)
    return {"number": number, "sites": sites, "no_scent": clues["scent"], "no_claw": clues["claw"],
            "seconds": seconds}


def parse_chill(text: object) -> int | None:
    body = re.sub(r"寒气[^\n。；;！!（）()]*?(?:满\s*4|达到\s*4|出界|离开|上限)[^\n。；;！!）)]*", "", body_of(text))
    for pattern in _CHILL:
        hits = pattern.findall(body)
        if hits:
            return min(CHILL_LIMIT, int(hits[-1]))
    return None


def parse_incense(text: object) -> tuple[int | None, int]:
    """(写明的累计支数, 这条消息里新得的支数)。"""
    body = body_of(text)
    amounts = _FOUND.findall(body)
    if amounts:
        return _num(amounts[-1]), 0
    totals = [next(part for part in hit if part) for hit in _INCENSE_TOTAL.findall(body)]
    return (min(INCENSE_LIMIT, _num(totals[-1])) if totals else None), len(_INCENSE_GAIN.findall(body))


def parse_settled(text: object) -> dict[str, Any] | None:
    """整局结束：谁拿了奖励、谁本周次数已满、是不是被寒气逼出界。后面还跟着新路段的不算。"""
    body = body_of(text)
    if _HELP.search(body) or parse_open(body) or parse_segment(body):
        return None
    rewarded = list(dict.fromkeys(name.casefold() for name in (*_REWARD.findall(body), *_REWARD_PLAIN.findall(body))))
    capped = [name for name in dict.fromkeys(n.casefold() for n in (*_CAPPED_LINE.findall(body), *_CAPPED_PLAIN.findall(body)))
              if name not in rewarded]
    if not rewarded and not _END.search(body):
        return None
    receipt = _RECEIPT.search(body)
    return {"rewarded": rewarded, "capped": capped,
            "received": _num(receipt[1]) if receipt else None, "held": int(receipt[2]) if receipt else None,
            "evicted": bool(re.search(r"逼出", body)),
            "incense": parse_incense(body)[0], "title": body.splitlines()[0][:60]}


def note_progress(run: dict[str, Any], text: object) -> None:
    """把一条消息里的寒气和得香记进 ``run``：写了累计就按累计，只写「得香一支」就每段最多加一支。"""
    chill = parse_chill(text)
    if chill is not None:
        run["chill"] = chill
    total, gained = parse_incense(text)
    if total is not None:
        run["incense"] = max(run["incense"], total)
    elif gained and run["segment"] not in run["gained"]:      # 同一条结果可能推来好几遍
        run["gained"].append(run["segment"])
        run["incense"] = min(INCENSE_LIMIT, run["incense"] + 1)


def kicked_ok(text: object) -> bool:
    """``.请离`` 的官方回执是不是真请离了。"""
    body = body_of(text)
    return bool(_KICKED.search(body)) and not _NOT_KICKED.search(body)


def is_disbanded(text: object) -> bool:
    """广寒界（或没写是哪个副本）的散队通知；是不是自己这一队，由调用方按名字和回复对象判断。"""
    body = body_of(text)
    return bool(_DISBAND.search(body)) and not _other_game(body) and not (
        _HELP.search(body) or parse_open(body) or parse_join(body) or parse_segment(body))


def is_our_disband(message: Any, run: dict[str, Any], ours: set[str]) -> bool:
    """散队通知算不算这一局（``run``）的：同群别的队也会散，认错了会把正在打的一局丢掉。

    点了名看名字；没点名看它回的是不是本局的召集；都看不出来时，只在集结阶段认写明广寒界的。
    """
    if not is_disbanded(message.text):
        return False
    body = body_of(message.text)
    names = names_in(body)
    if names:
        return bool(ours & set(names))
    replied = int(getattr(message, "reply_to_msg_id", 0) or 0)
    if replied and replied in {int(run["open_id"]), int(run.get("call_id") or 0)}:
        return True
    return not run["segment"] and "广寒" in body
