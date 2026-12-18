"""Parse official group messages and summon prompts for 魔金山脉, 冥河之地, and 天渊巡界."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from . import mojin as mj

NAMES = {"mojin": "魔金山脉", "minghe": "冥河之地", "tianyuan": "天渊巡界"}
# 2026-12-15 官方指南：三本都改成灵界专属——真·炼虚初期以上（半步炼虚不算）、单人也能到期出发、不占每群每天 30 局凡界公共额度
MAX_PARTY = {"mojin": 5, "minghe": 5, "tianyuan": 4}
REALM_REFUSED = re.compile(
    r"境界(?:尚|还|仍)?(?:不足|不够|不符|过低|未到|未达|未及)|半步炼虚|(?:需|须|要)[^\n]{0,8}炼虚|炼虚[^\n]{0,8}(?:以上|方可|才能|才可)"
)
WEEKLY_CAP_TEXT = re.compile(
    r"(?:本周[^\n]*(?:有奖|归档|陪查)?(?:次数|局数|额度)?已(?:用完|满|打满|达上限)|"
    r"(?:魔金山脉|冥河之地|天渊巡界)[^\n]*(?:有奖|归档|陪查)?(?:次数|局数)?已(?:用完|满|打满)|"
    r"(?:有奖|归档)(?:次数|局数)已(?:用完|满|打满)|"
    r"打满不可再(?:开局|加入)|"
    r"两项均满[^\n]*不可再)"
)
_OPT_TAG = r"(?:\s*[（(][^）)\n]{1,64}[）)])*"
_PAREN_TAG = re.compile(r"[（(][^）)\n]{1,64}[）)]")
_RULE_HINT_RE = re.compile(
    r"每主魂(?:每周|每日)[^\n。！？!]*|[（(][^）)\n]*(?:打满不可再|两项均满)[^）)\n]*[）)]"
)
JOIN = {"mojin": ".入山", "minghe": ".入冥河", "tianyuan": ".随巡"}
RECRUIT_WINDOWS = {"mojin": 180, "minghe": 120, "tianyuan": 90}
CALL = {
    "mojin": re.compile(
        r"【魔金山脉[^】]*】\s*@?([^\s，。、（(：:]+)" + _OPT_TAG + r"\s*(?:要进山|召集|[^\n]{0,20}\.入山)"
    ),
    "minghe": re.compile(
        r"【冥河之地\s*[·・]\s*夺乳探队召集】\s*(?:[^\s@（(]{0,8}(?:队长|探队|修士)\s+)?@?([^\s（(，。！!\n]+)"
    ),
    "tianyuan": re.compile(
        r"【天渊巡界\s*[·・]\s*浮黎沼泽召集】\s*(?:[^\s@（(]{0,8}(?:巡卫|青冥卫|修士)\s+)?@?([^\s（(，。！!\n]+)" + _OPT_TAG + r"\s*(?:在|发起|召集|领令)"
    ),
}
START = {
    "mojin": re.compile(r"【魔金山脉】\s*(@?[^\n]+?)\s*循着金色山岩"),
    "minghe": re.compile(r"【冥河之地\s*[·・]\s*雷潭开战[！!]?】\s*探队成员[：:]\s*(.+?)\s*踏入"),
    "tianyuan": re.compile(r"【天渊巡界\s*[·・]\s*[^】]+】[\s\S]{0,60}?出阵[！!]?[\s\S]{0,60}?巡卫队(?:[（(][^）)\n]*[）)])?[：:]\s*([^\n]+)"),
}
MINGHE_RESULT = re.compile(r"雷兽施展【[^】]+】(?:[（(]应以\s*(\S+?)\s*应对|[^\n]*?以\s*(\S+?)\s*破招)")
MINGHE_MOVE = re.compile(r"【冥河之地\s*[·・]\s*第\s*(\d+)\s*回合】[\s\S]{0,160}?征兆[：:]\s*([^\n]+)")
MINGHE_CHOICE = re.compile(r"请队长\s*@?([^\s（(]+)" + _OPT_TAG + r"\s*在\s*(\d+)\s*(秒|分钟|分)内拍板抉择")
MINGHE_GUARD = re.compile(r"【冥河半路截道[！!]?】")
MINGHE_MOVES = {"避雷": ("紫电", "雷瀑", "翻沸", "雷光倾泻"),
                 "破罡": ("煞罡", "刀轮", "横扫"), "斩兽": ("雷核", "空门", "金光")}
CANDIDATE = re.compile(r"([ABC])\s*[：:]\s*([^\s/•，,]+)")
CANDIDATE_LINE = re.compile(r"(?:候选|待核判断)[：:]\s*([^\n]+)")
CANDIDATE_BULLET = re.compile(r"(?m)^\s*[•·\-]\s*([ABC])\s*[：:]\s*([^\s/•，,]+)")
SEGMENT = re.compile(r"第\s*(\d+)\s*段查验\s*[（(]\s*(\d+)\s*(秒|分钟|分)|【深入雾中\s*[·・]\s*第\s*(\d+)\s*段深查】")
EVIDENCE = re.compile(r"执行\s*(?:照盘|验痕|护队)\s*→\s*获得【[^】]+】[：:]\s*([^\n]+)")
ALERT = re.compile(r"警戒(?:升至)?\s*(\d)\s*/\s*3")
# 只认「获得【…证据】：」这种结算行：规则说明、缺证提示里也会写到证据的名字，那不算到手
GOT_PAN = re.compile(r"获得【照盘证据】[：:]")
GOT_MARK = re.compile(r"获得【验痕证据】[：:]")
PATROL_ACT = re.compile(r"(?m)^\s*[•·]?\s*@?([^\s（(@]+)" + _OPT_TAG + r"\s*执行\s*(?:照盘|验痕|护队)")
USERNAME = re.compile(r"[A-Za-z]\w{3,31}", re.ASCII)
DECIDE = re.compile(r"交牒抉择\s*[（(]\s*(\d+)\s*(秒|分钟|分)")
TIANYUAN_END = re.compile(r"【浮黎巡界\s*[·・](?!\s*第\s*\d)\s*([^】]+)】")
TIANYUAN_TRUTH = re.compile(r"案卷《[^》·]+·\s*([^》]+?)》(?:判断无误|证据确凿)")
TIANYUAN_MISJUDGE_TRUTH = re.compile(r"真相实为[：:]\s*[^·。\n]+·\s*([^。\n]+)")
TRUTH_ALIASES = {
    "异族诱饵": "一件诱饵",
    "遗落真令": "掉落的巡卫真令",
    "异族假令": "异族布下的假令",
    "旧禁制回响": "旧禁制回响",
    "影族探子": "影族探子",
    "沼兽往返": "沼兽往返",
}
CUES = {
    "旧禁制回响": (
        "旧残桩", "同一根", "涨落", "阵纹", "泥壳完好", "未碎",
        "旧刻", "断纹", "残阵", "残阵回响", "残桩断口",
    ),
    "影族探子": (
        "人形浅印", "人形", "逆着", "稳定移动", "离开残桩",
        "全无兽爪", "影族", "探子",
    ),
    "沼兽涉水": (
        "兽爪", "爪痕", "爪印", "缺了一爪", "缺爪", "兽印",
        "鳞", "涉水", "水花", "腥",
    ),
    "沼兽往返": (
        "缺了一爪", "缺爪", "同形兽印", "兽印", "脚印", "首尾相接",
        "水流加快", "连续游动", "游动轨迹", "回游湾", "新鲜湿印",
        "兽爪", "爪痕", "爪印", "涉水", "水花", "腥",
    ),
    "一件诱饵": (
        "固定节拍", "严格交替", "钉死", "交汊正中", "戛然而止",
        "极细丝线", "丝线", "水下细线", "沉入水底",
        "引灵坠", "交替明灭", "异族引灵坠", "诱饵",
    ),
    "掉落的巡卫真令": (
        "磨旧", "交接编号", "报失", "上一巡报失", "原始记录",
        "早先巡路", "一路延伸", "沼水漫过时才微亮", "离开水面即刻熄灭", "巡卫真令",
    ),
    "异族布下的假令": (
        "刻痕发新", "旧锈竟越过", "越过槽口", "新插芦管", "换气芦管", "芦管",
        "离水后仍", "每隔三息", "固定闪动", "毫无衰减", "早已同期入库", "同期入库", "假令",
    ),
}
NEGATED = re.compile(r"(?:全无|并无|没有|未见|不见|毫无)[^，。；\n]*")


def actor(value: str) -> str:
    return value.strip().lstrip("@").casefold()


def starting_team(started: re.Match) -> list[str]:
    """出发名单按官方顺序排列，第一位是队长。"""
    raw_team = _PAREN_TAG.sub("", started[1])
    raw_team = re.split(r"[｜|]", raw_team, maxsplit=1)[0]
    raw_team = re.sub(r"\s*(?:共\s*\d+\s*人|警戒\s*\d+\s*/\s*\d+)\s*$", "", raw_team)
    return [actor(name) for name in re.split(r"[、，,\s]+", raw_team) if name.strip()]


def recruitment_seconds(kind: str, text: str | None) -> int:
    """Parse advertised recruitment duration in seconds from an opening card."""
    body = str(text or "")
    cleaned = re.sub(r"\d+\s*秒\s*确认倒计时", "", body)
    m = re.search(r"(\d+)\s*(秒|分钟|分)\s*(?:内|后)", cleaned)
    if m:
        val = int(m[1]) * (60 if m[2] in ("分钟", "分") else 1)
        if 30 <= val <= 600:
            return val
    return int(RECRUIT_WINDOWS.get(kind, 120))


def _prompt_seconds(num_str: str | None, unit_str: str | None, default: int) -> int:
    if not num_str:
        return default
    val = int(num_str) * (60 if (unit_str or "") in ("分钟", "分") else 1)
    return val if 15 <= val <= 300 else default


DISBAND_WORDS = ("凑不齐", "人数不足", "无人同行", "已解散", "解散", "散了",
                 "已取消", "集结超时", "招募超时", "未能成行", "此行作罢")


def is_disbanded(kind: str, body: str) -> bool:
    """官方说这一局没成行；开打以后面板里的「散」字不算。"""
    if kind == "mojin":
        return not mj.last_round(body) and ("魔金山脉" in body or "魔猿" in body) and any(w in body for w in mj.DISBAND)
    if any(w in body for w in ("轮", "回合", "段查验", "交牒抉择")):
        return False
    ours = NAMES[kind] in body or (kind == "tianyuan" and "浮黎巡界" in body)
    return ours and any(w in body for w in DISBAND_WORDS)


def _resolve_truth_candidate(truth_name: str, candidates: dict[str, str]) -> str:
    clean = str(truth_name or "").strip()
    if not clean:
        return ""
    if clean in candidates.values():
        return clean
    aliased = TRUTH_ALIASES.get(clean)
    if aliased and (not candidates or aliased in candidates.values()):
        return aliased
    if candidates:
        best = max(candidates.values(), key=lambda c: len(set(c) & set(clean)))
        if len(set(best) & set(clean)) >= 2:
            return best
    return aliased or clean


def is_weekly_cap_reply(text: str | None) -> bool:
    """Return True when ``text`` is an official weekly-cap refusal (never an open/join/help card)."""
    body = str(text or "").strip()
    if not body:
        return False
    if any(pattern.search(body) for pattern in (*CALL.values(), *START.values())):
        return False
    if TIANYUAN_END.search(body):
        return False
    if any(m in body for m in ("跟上了队伍", "加入了队伍", "加入天渊巡界队", "已随巡", "随巡成功", "已入队", "已成功加入", "看规则")):
        return False
    if re.search(r"【[^】]*帮助】", body):
        return False
    if "【" in body and any(cmd in body for cmd in JOIN.values()):
        return False
    stripped = _RULE_HINT_RE.sub("", body)
    return bool(WEEKLY_CAP_TEXT.search(stripped))


def judgement(candidates: dict[str, str], evidence: list[str], learned: dict) -> str:
    def score(pair: tuple[str, str]) -> int:
        _, label = pair
        total = 0
        for line in evidence:
            positive = NEGATED.sub("", line)
            hints = CUES.get(label, ()) + tuple(label[i:i+2] for i in range(len(label)-1))
            total += sum(cue in (line if cue.startswith("全无") else positive) for cue in hints)
            total += 20 * int((learned.get(line) or {}).get(label, 0))
        return total

    return max(candidates.items(), key=score, default=("A", ""))[0]


@dataclass
class Expedition:
    kind: str
    opener: str
    team: list[str] = field(default_factory=list)
    candidates: dict[str, str] = field(default_factory=dict)
    evidence: list[str] = field(default_factory=list)
    alert: int = 0
    omen: str = ""
    submitted: str = ""
    outcome: str = ""
    got_pan: bool = False
    got_mark: bool = False
    executed: set[str] = field(default_factory=set)
    settled: bool = False
    archived: dict[str, str] = field(default_factory=dict)
    rewards: set[str] = field(default_factory=set)
    capped: set[str] = field(default_factory=set)
    escorted: set[str] = field(default_factory=set)      # 天渊：结算行写「陪查 … 青冥军功+N」的本队成员
    escort_full: set[str] = field(default_factory=set)   # 天渊：结算行明说陪查军功本周已领满
    sword_used: set[str] = field(default_factory=set)    # 魔金：本场已触发或确认已出鞘的账号名
    acted: set[str] = field(default_factory=set)         # 天渊：官方结算行里真的出过手的人
    asked: dict[int, str] = field(default_factory=dict)  # 天渊：自家只有一个号时，每段派给他的活

    def guests(self, ours: set[str]) -> list[str]:
        """队里寶典管不到的人。出阵名单里混进的人数、标点不算人。"""
        return [name for name in self.team if name not in ours and USERNAME.fullmatch(name)]

    def read(self, text: str, ours: set[str], learned: dict) -> tuple[str, int, list[tuple[str, str]]] | None:
        started = START[self.kind].search(text)
        if started:
            team = starting_team(started)
            if not team or team[0] != self.opener:
                return None
            self.team = team
        elif self.kind == "mojin" and not self.team and mj.last_round(text):
            named = mj.party(text)
            if self.opener in named:
                self.team = [actor(name) for name in sorted(named)]
        if not self.team:
            return None
        if self.kind == "mojin":
            return self._mojin(text, ours, learned)
        if self.kind == "minghe":
            return self._minghe(text, ours, learned)
        return self._tianyuan(text, ours, learned)

    def _mojin(self, text: str, ours: set[str], learned: dict):
        self.sword_used.update(mj.sword_owners(text))
        found = mj.last_round(text)
        head = text[:found.start()] if found else text
        if self.omen and any(word in head for word in ("回合", "魔猿", "应对", "凶性", "元气")):
            truth = mj.truth_of(head)
            if truth:
                counts = learned.setdefault(self.omen, {})
                if isinstance(counts, dict):
                    counts[truth] = int(counts.get(truth, 0)) + 1
                self.omen = ""
        clean_text = mj.strip_rule_footers(text)
        for name in self.team:
            if re.search(rf"(?im)^\s*[•·\-]?\s*@?{re.escape(name)}{_OPT_TAG}[\s：:]*修为\s*[+＋]", clean_text):
                self.rewards.add(name)
        for name in mj.FULL_LINE.findall(clean_text):
            self.capped.add(actor(name))
        if not mj.OPEN.search(text) and not found and ("魔金" in clean_text or "魔猿" in clean_text or "斩猿" in clean_text) and (
            mj.SETTLE_LINE.search(clean_text) or mj.FULL_LINE.search(clean_text)
            or re.search(r"【魔金山脉[^】]*】[^\n]*(?:斩猿而归|无功而返|失败|败退|撤退|落败|折返|退走|覆没|溃败|逃遁)", clean_text)
        ):
            self.settled = True
            return None
        if not found:
            return None
        segment = text[found.start():]
        omen = mj.omen_of(segment)
        self.omen = omen
        move = mj.choose_move(omen, learned if isinstance(learned, dict) else {}) or mj.FALLBACK
        seconds = mj.prompt_seconds(segment, mj.ROUND_WINDOW)
        members = [name for name in self.team if name in ours]
        return f"round{found.group(1)}", max(10, seconds - mj.CUTOFF_MARGIN), [(name, f".{move}") for name in members]

    def _minghe(self, text: str, ours: set[str], learned: dict):
        correct = MINGHE_RESULT.search(text)
        if correct and self.omen:
            move = correct[1] or correct[2]
            if move in MINGHE_MOVES:
                learned[self.omen] = move
        for name in self.team:
            if re.search(rf"(?im)^\s*[•·\-]?\s*@?{re.escape(name)}{_OPT_TAG}\s+冥河神乳\s*[+＋]\s*\d+", text):
                self.rewards.add(name)
            if re.search(rf"(?im)^\s*[•·\-]?\s*@?{re.escape(name)}{_OPT_TAG}[\s：:].*(?:(?:有奖)?次数已(?:满|用完)|有奖已满)", text):
                self.capped.add(name)
        if self.rewards or (self.capped and ("冥河之地" in text or "冥河截道得手" in text)) or re.search(
            r"【冥河之地[^】]*(?:溃败|覆没|失败|败退|撤退|无功而返)[^】]*】", text
        ):
            self.settled = True
            return None
        patterns = (("round", MINGHE_MOVE), ("choice", MINGHE_CHOICE), ("guard", MINGHE_GUARD))
        prompts = [(m.start(), key, m) for key, pattern in patterns for m in pattern.finditer(text)]
        if not prompts:
            return None
        _, key, prompt = max(prompts, key=lambda entry: entry[0])
        members = [name for name in self.team if name in ours]
        if key == "round":
            self.omen = prompt[2].strip()
            move = learned.get(self.omen) or next((m for m, cues in MINGHE_MOVES.items()
                                                  if any(cue in self.omen for cue in cues)), "破罡")
            sec_m = re.search(r"[（(]\s*(\d+)\s*(秒|分钟|分)|(\d+)\s*秒内", text[prompt.start():])
            secs = _prompt_seconds(sec_m[1] or sec_m[3], sec_m[2] or "秒", 45) if sec_m else 45
            return f"round{prompt[1]}", max(10, secs - 6), [(name, f".渡冥河 {move}") for name in members]
        if key == "choice":
            leader = actor(prompt[1])
            secs = _prompt_seconds(prompt[2], prompt[3], 45)
            return "choice", max(10, secs - 6), [(leader, ".深潜雷潭")] if leader == self.opener and leader in ours else []
        sec_m = re.search(r"[（(]\s*(\d+)\s*(秒|分钟|分)|(\d+)\s*秒内", text[prompt.start():])
        secs = _prompt_seconds(sec_m[1] or sec_m[3], sec_m[2] or "秒", 40) if sec_m else 40
        return "guard", max(10, secs - 6), [(name, ".护乳") for name in members]

    def _tianyuan(self, text: str, ours: set[str], learned: dict):
        if GOT_PAN.search(text):
            self.got_pan = True
        if GOT_MARK.search(text):
            self.got_mark = True
        self.acted.update(actor(name) for name in PATROL_ACT.findall(text))
        self.evidence = list(dict.fromkeys([*self.evidence, *(s.strip() for s in EVIDENCE.findall(text))]))
        alerts = ALERT.findall(text)
        if alerts:
            self.alert = int(alerts[-1])
        c_bullets = dict(CANDIDATE_BULLET.findall(text))
        c_line_m = CANDIDATE_LINE.search(text)
        c_line = dict(CANDIDATE.findall(c_line_m[1])) if c_line_m else {}
        candidates = c_line or c_bullets or dict(CANDIDATE.findall(text))
        if candidates:
            self.candidates.update(candidates)
        end_m = TIANYUAN_END.search(text)
        if end_m:
            self.outcome = end_m.group(1).strip().rstrip("！!")
            for name in self.team:
                new = re.search(rf"(?im)^\s*[•·\-]?\s*@?{re.escape(name)}{_OPT_TAG}\s+(?:新归档|补完整)《([^》]+)》", text)
                if new:
                    self.archived[name] = new[1]
                elif re.search(rf"(?im)^\s*[•·\-]?\s*@?{re.escape(name)}{_OPT_TAG}[\s：:].*(?:六案全齐|正式巡界|修为\s*[+＋]\s*\d+)", text) and not re.search(
                    rf"(?im)^\s*[•·\-]?\s*@?{re.escape(name)}{_OPT_TAG}[\s：:].*(?:陪查|慰劳|归档已满|次数已|误判|证据不足|强制返阵|失败)", text
                ):
                    self.archived[name] = "六案全齐"
                if re.search(rf"(?im)^\s*[•·\-]?\s*@?{re.escape(name)}{_OPT_TAG}[\s：:].*(?:(?:有奖|归档)?次数已(?:满|用完)|归档已满|有奖已满|两项均满)", text):
                    self.capped.add(name)
                if re.search(rf"(?im)^\s*[•·\-]?\s*@?{re.escape(name)}{_OPT_TAG}[\s：:].*陪查.*青冥军功\s*[+＋]\s*\d+", text):
                    self.escorted.add(name)
                if re.search(rf"(?im)^\s*[•·\-]?\s*@?{re.escape(name)}{_OPT_TAG}[\s：:].*陪查[^\n]*?(?:已满|领满|已用完|次数已)", text):
                    self.escort_full.add(name)
            if self.evidence:
                truth_label = ""
                truth_m = TIANYUAN_TRUTH.search(text)
                mis_m = TIANYUAN_MISJUDGE_TRUTH.search(text)
                if truth_m:
                    truth_label = self.candidates.get(self.submitted) or _resolve_truth_candidate(truth_m[1], self.candidates)
                elif mis_m:
                    truth_label = _resolve_truth_candidate(mis_m[1], self.candidates)
                if truth_label:
                    for line in self.evidence:
                        counts = learned.setdefault(line, {})
                        counts[truth_label] = int(counts.get(truth_label, 0)) + 1
            self.settled = True
            return None
        segments, decisions = list(SEGMENT.finditer(text)), list(DECIDE.finditer(text))
        if not segments and not decisions:
            return None
        if segments and (not decisions or segments[-1].start() > decisions[-1].start()):
            prompt = segments[-1]
            seg_num = int(prompt[1] or prompt[4])
            seg_secs = _prompt_seconds(prompt[2], prompt[3], 45)
            risky = bool(re.search(r"无\s*\.巡查\s*护队\s*则", text[prompt.start():]))
            members = [name for name in self.team if name in ours]
            base_ev = ("照盘", "验痕") if (self.got_mark and not self.got_pan) else ("验痕", "照盘")
            roles = ("护队", *base_ev) if risky else (*base_ev, "护队")
            if len(members) == 1:
                role = self.asked.get(seg_num) or self._lone_role(seg_num, risky)
                self.asked[seg_num] = role
                orders = [(members[0], f".巡查 {role}")]
            elif len(members) >= 4:
                shift = (seg_num - 1) % len(members)
                rotated = members[shift:] + members[:shift]
                roles4 = (*roles, "护队")
                orders = [(n, f".巡查 {r}") for n, r in zip(rotated, roles4)]
            else:
                orders = [(n, f".巡查 {r}") for n, r in zip(members, roles)]
            return f"segment{seg_num}", max(10, seg_secs - 6), orders
        dec_m = decisions[-1]
        dec_secs = _prompt_seconds(dec_m[1], dec_m[2], 35)
        tail = text[dec_m.start():]
        if ".交牒 深入" in tail and self._worth_deeper(ours):
            command = "深入"
        else:
            command = judgement(self.candidates, self.evidence, learned)
            self.submitted = command
        return f"decide:{command}", max(10, dec_secs - 6), [(self.opener, f".交牒 {command}")] if self.opener in ours else []

    def _missing_evidence(self) -> list[str]:
        missing = [kind for kind, got in (("验痕", self.got_mark), ("照盘", self.got_pan)) if not got]
        # 派过却没见到结算行的往后排，别两段都押同一样
        return sorted(missing, key=list(self.asked.values()).count)

    def _lone_role(self, seg_num: int, risky: bool) -> str:
        """队里只有一个自家号：两样证据靠他自己凑齐，同行来没来都不至于「证据不足」。"""
        if risky and self.alert >= 2:
            return "护队"                                 # 再涨就强制返阵
        missing = self._missing_evidence()
        if missing:
            return missing[0]
        return "护队" if risky and seg_num < 3 else "验痕"   # 深查那段要佐证

    def _worth_deeper(self, ours: set[str]) -> bool:
        if self.alert > 1:
            return False
        if self.alert == 0 or self._missing_evidence() or len(ours.intersection(self.team)) > 1:
            return True
        # 深入先 +1 警戒：唯一的自家号只能去护队，佐证得有同行来拿；没人出过手就见好就收
        return bool(self.acted.intersection(self.guests(ours)))
