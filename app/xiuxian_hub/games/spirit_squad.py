"""灵界队员。小群只能点名和分工，行动窗口、队伍和去处以游戏群官方面板为准。"""
from __future__ import annotations

import re
from typing import Any
from ..core.parsing import plain
from . import expeditions as exp, guanghan as gh, mojin as mj

JOIN = {**exp.JOIN, "guanghan": ".入界"}
MAX_PARTY = {**exp.MAX_PARTY, "guanghan": gh.MAX_PARTY}
LIMIT = {"mojin": mj.RUN_MAX_SECONDS, "minghe": 900, "tianyuan": 720, "guanghan": 720}
ROLE = re.compile(r"\.巡查\s+(护队|照盘|验痕)(?![\w])")
SITE = re.compile(r"\.探\s+([\u3400-\u9fff]{1,16})(?![\w])")
SEGMENT = re.compile(r"第\s*([123])\s*(?:/\s*3\s*)?段")
LEADER = re.compile(r"(?:队长|带队人?)\s*[：:]?\s*@?([a-zA-Z0-9_]{3,32})(?![a-zA-Z0-9_])")
REFUSED = re.compile(r"没有正在|没能|来晚|来迟|已满员|队伍已满|无法|不能|不可加入|未(?:能|成功|加入)|失败|已解散|被请离|已在其他")
# 不能把别的玩法的「第 N 回合」或单独的「修为+」当成本局面板。
RELATED = {"mojin": re.compile("魔金|魔猿|斩猿|凶性|【斩灵】"), "minghe": re.compile("冥河|雷潭|雷兽|护乳|拍板抉择"),
           "tianyuan": re.compile("天渊巡界|浮黎巡界|段查验|段深查|交牒抉择")}


def opening(kind: str, text: str) -> tuple[str, int] | None:
    body = plain(text)
    if "帮助】" in body or JOIN[kind] not in body:
        return None
    if kind == "guanghan":
        card = gh.parse_open(body)
        return (card["leader"], card["seconds"]) if card else None
    match = exp.CALL[kind].search(body)
    if not match or (kind == "mojin" and mj.last_round(body)):
        return None
    return exp.actor(match[1]), exp.recruitment_seconds(kind, body)


def closed(kind: str, text: str) -> bool:
    """查房时排除同话题里已经开战、满员或解散的旧招募。"""
    if "帮助】" in text:
        return False
    size = MAX_PARTY[kind]
    if re.search(rf"{size}\s*/\s*{size}", text) and re.search(r"入队|加入|跟上了|随巡|入界|同行", text):
        return True
    if kind == "guanghan":
        return gh.is_relevant(text) and bool("界门一开" in text or gh.parse_segment(text) or gh.is_disbanded(text)
                                             or gh.parse_settled(text) or (gh.parse_join(text) or {}).get("count") == size)
    if not RELATED[kind].search(text):
        return False
    return bool(exp.START[kind].search(text) or (kind == "mojin" and mj.last_round(text))
                or (kind == "minghe" and exp.MINGHE_MOVE.search(text))
                or (kind == "tianyuan" and exp.TIANYUAN_END.search(text))
                or re.search(r"已解散|已取消|集结超时|已满员|队伍已满", text))


def rejected(kind: str, body: str) -> bool:
    """仅检查本号入队指令的直接回复。开战面板里可能包含失败、满员等规则。"""
    panel = gh.parse_segment(body) if kind == "guanghan" else exp.START[kind].search(body)
    return not panel and bool(REFUSED.search(body) or exp.is_weekly_cap_reply(body)
                              or (kind == "guanghan" and gh.parse_refusal(body)) or exp.REALM_REFUSED.search(body))


def joined(kind: str, text: str, me: str, captain: str) -> bool:
    """只用于直接回复本号入队命令的官方回执。"""
    body = plain(text)
    if not body or REFUSED.search(body) or opening(kind, body) or "帮助】" in body:
        return False
    names = set(gh.names_in(body))
    if names and me not in names and not (names == {captain} and "你" in body):
        return False
    if kind == "guanghan":
        return bool(gh.parse_join(body) and re.search("站到了?界门前|随.*入界|已入界|入界成功|已在界|加入|跟上了|已入队", body))
    if kind == "mojin":
        return bool(mj.JOINED.search(body))
    if kind == "tianyuan" and re.search(r"已随巡|随巡成功|加入天渊巡界队", body):
        return True
    party = "探队|冥河" if kind == "minghe" else "巡卫队|巡界队|天渊"
    return bool(re.search(rf"(?:已(?:成功)?加入了?|加入了)(?:{party}|队伍|[（(，。！!]|$)|已入队|跟上了队伍", body))


def departed(body: str, me: str) -> bool:
    """队长请离其他队员时，不能因页首提到本号就中断本号的跟队。"""
    who = rf"@{re.escape(me)}(?![a-zA-Z0-9_])"
    return bool(re.search(
        rf"{who}\s*(?:已)?(?:被请离|被移出|被踢出|离开队伍)|"
        rf"(?:已将|请离了|已请离|移出|踢出|请出了)\s*{who}(?=[^\n]*(?:请离|移出|踢出)|[，。！!\s]*$)", body, re.I))


def assignment(kind: str, text: str, me: str) -> tuple[str, str] | None:
    """只取点到本号的那一行，拒绝含多个行动、否定词或指令拼接的消息。"""
    if kind not in ("tianyuan", "guanghan") or any(x in text for x in ("取消", "不要", "不用", "别发")):
        return None
    lines = [s for s in plain(text).splitlines() if me in gh.names_in(s)]
    if len(lines) != 1 or lines[0].count(".") != 1:
        return None
    if kind == "tianyuan":
        role = ROLE.search(lines[0])
        return ("role", role[1]) if role else None
    number, site = SEGMENT.search(text), SITE.search(lines[0])
    return ("site" + number[1], site[1]) if number and site else None


def advance(room: dict[str, Any], body: str, me: str, learned: dict) -> tuple[str, str, int] | None:
    """推进一条官方消息，只返回本号队员指令。状态仅存 JSON 基本类型。"""
    kind, leader = room["kind"], room["captain"]
    if "帮助】" in body or opening(kind, body):
        return None
    if kind == "guanghan":
        return _guanghan(room, body, me)
    if not RELATED[kind].search(body):
        return None
    if kind == "mojin" and me in mj.sword_owners(body):
        room["sword_used"] = True
    start = exp.START[kind].search(body)
    if start:
        team = exp.starting_team(start)
        if not team:
            return None
        if team[0] != leader:
            room["end"] = "出发名单与召集队长不符"
            return None
        if me not in team:
            room["end"] = "出发名单没有本号"
            return None
        room.update(confirmed=True, team=team)
    elif kind == "mojin" and mj.last_round(body):
        named = mj.party(body)
        if named:
            if me not in named or leader not in named:
                return None
            room.update(confirmed=True, team=sorted(named))
    if not room["confirmed"]:
        return None
    if (kind == "tianyuan" and exp.SEGMENT.search(body)
            and not room.get("team") and not room.get("guide", {}).get("role")):
        return None  # 漏掉出阵顺序时，只有收到本号明确分工才能巡查
    if kind == "minghe" and exp.MINGHE_CHOICE.search(body):
        room.pop("pending", None)
    if kind == "tianyuan" and exp.DECIDE.search(body):
        room.pop("pending", None)
    run = exp.Expedition(kind, leader, team=room.get("team") or [leader, me], omen=room.get("omen", ""),
                         got_pan=room.get("got_pan", False), got_mark=room.get("got_mark", False))
    # 用整队顺序算巡查分工，绝不发送队长的交牒、深入或深潜指令。
    action = run.read(body, set(run.team) - {leader} if kind != "tianyuan" else set(run.team), learned)
    room.update(omen=run.omen, got_pan=run.got_pan, got_mark=run.got_mark)
    if run.settled:
        named = set(run.archived) | run.escorted | run.rewards | run.capped | run.escort_full
        mentioned = set(gh.names_in(body))
        if mentioned and not mentioned.intersection(run.team) and not named:
            return None
        room["end"] = "官方结算" if me in named else "本局结束，本号奖励未确认"
        room["settled"] = True
        return None
    if not action:
        return None
    step, window, orders = action
    if step.startswith(("round", "segment")):
        number = int(re.search(r"\d+", step)[0])
        if number < room.get("round", 0):
            return None
        room["round"] = number
    command = dict(orders).get(me)
    if not command or command not in {".避空", ".结阵", ".斩猿", ".渡冥河 避雷", ".渡冥河 破罡", ".渡冥河 斩兽",
                                      ".护乳", ".巡查 验痕", ".巡查 照盘", ".巡查 护队"}:
        return None
    return step, command, window


def _guanghan(room: dict, body: str, me: str) -> tuple[str, str, int] | None:
    if not gh.is_relevant(body):
        return None
    names = set(gh.names_in(body))
    captain = room["captain"]
    if names and not {me, captain} & names:
        return None
    result = gh.parse_settled(body)
    if result:
        listed = me in result["rewarded"] or me in result["capped"]
        if room["confirmed"] and (listed or (room.get("segment") and (not names or captain in names))):
            room["end"] = "本局结束，本号奖励未确认"
            if me in result["rewarded"]:
                room["end"] = "官方确认获得修为"
            elif me in result["capped"]:
                room["end"] = "本周奖励次数已满"
            room["settled"] = True
            room["rewarded"] = me in result["rewarded"]
            room["capped"] = me in result["capped"]
        return None
    segment = gh.parse_segment(body)
    if not segment or not segment["number"] or len(segment["sites"]) != 3:
        return None
    if names and me not in names:
        return None
    if not room["confirmed"] and not {me, captain}.issubset(names | set(room.get("team", []))):
        return None
    number = segment["number"]
    if number <= room.get("segment", 0):
        return None
    roster = sorted({me, captain, *names, *room.get("team", [])} - {""})
    chill = gh.parse_chill(body)
    room.update(confirmed=True, segment=number, sites=segment["sites"], team=roster,
                chill=chill if chill is not None else room.get("chill", 0))
    if room.get("spread"):
        site = gh.spread_moves(roster, segment["sites"]).get(me)
        if not site:
            room["end"] = "零香分路需要确认 2–3 人和三个去处，停止自动选路"
    else:
        site = gh.plan_moves(roster, segment, number=number, chill=room["chill"]).get(me)
    if site and re.fullmatch(r"[\u3400-\u9fff]{1,16}", site):
        return f"site{number}", f".探 {site}", segment["seconds"] - 6
    return None
