"""魔金山脉·猎魔猿：消息解析与出招选择（纯函数，移植自原项目 biz_mojin）。

消息格式按实战首场的原文写：
起头「【魔金山脉】@X 要进山猎一头持残刃的魔猿。3 分钟内发 .入山 同行…」，加入回执「你跟上了队伍（2/5）。」，
回合「@a @b @c ⏎ 【魔猿·第1/8回合】<起手> ⏎ .避空 .结阵 .斩猿（60 秒）　凶性 6　元气 3」，
回合结果「是【挥刃裂空】！众人应对得当，魔猿凶性 -1（剩 2）。」，
斩灵「【斩灵】@X 的玄天斩灵剑自行出鞘…」（再发回「神剑这一场已经出过手了。」），
结算「【魔金山脉】斩猿而归！ ⏎ @X 修为+42858 灵石+2268 碎片精粹+1」。
撼山的起手、答错时的结果、输了的结算还没见过，按宽松写法认。
"""
from __future__ import annotations

import re

ANSWERS = ("避空", "结阵", "斩猿")
# 挥刃、捶胸、撼山均对照实战原文；再兜底常见同义词
CUES = (("避空", ("挥刃", "裂空", "刃光", "刀光", "撕裂", "虚空", "空间", "褶", "布帛")),
        ("结阵", ("撼山", "山岳", "山石", "地动", "山摇", "跺", "按地", "震颤", "碎石", "山岩")),
        ("斩猿", ("捶胸", "嗜血", "空门", "破绽")))
FALLBACK = "避空"
JOIN_WINDOW, ROUND_WINDOW = 180, 45                        # 回合秒数提示里写了就按提示
CUTOFF_MARGIN = 8
RUN_MAX_SECONDS = 20 * 60
_OPT_TAG = r"(?:\s*[（(][^）)\n]{1,64}[）)])*"
_LABEL = r"[^\s@｜|()（）<>`、，,：:；;…。！!？?]{1,64}"
OPEN = re.compile(r"【魔金山脉[^】]*】\s*@?([^\s，。、（(：:]+)" + _OPT_TAG + r"\s*(?:要进山|召集|[^\n]{0,24}\.入山)")
ROUND = re.compile(r"第\s*(\d+)\s*(?:/\s*\d+\s*)?回")
SECONDS = re.compile(r"(?:[（(]\s*|剩\s*)(\d+)\s*(秒|分钟|分)")
JOINED = re.compile(r"跟上了队伍|已在队|已经在队|已(?:成功)?加入|加入了队伍|已入山|已入队")
TRUTH = re.compile(r"(?:应以|应当|当以|该以|正解[是为]?|使的是|实为|其实是|原来是)\s*[.]?([^，。！；：:\s（(]{1,8})"
                   r"|是【([^】]{2,8})】")
SETTLE_LINE = re.compile(r"^\s*[•·\-]?\s*@?([^\s：:，(（]+)" + _OPT_TAG + r"[\s：:]*修为\s*[+＋]", re.M)
_RULE_FOOTER_STRIP_RE = re.compile(r"(?m)^[^\n]*(?:每个?主魂每周|每周前\s*\d+\s*次有奖|打满不可再|规则[：:]|说明[：:])[^\n]*$")
FULL_LINE = re.compile(
    r"^\s*[•·\-]?\s*@?(?!【|规则|说明|每个?主魂每周)([^\s：:，(（]+)" + _OPT_TAG
    + r"[\s：:](?![^\n]*(?:打满不可再|每周前\s*\d+\s*次有奖))[^\n]*(?:(?:有奖)?次数已(?:满|用完)|有奖已满|已打满|本周[^\n]{0,10}打满)",
    re.M,
)


def strip_rule_footers(text: str | None) -> str:
    return _RULE_FOOTER_STRIP_RE.sub("", str(text or ""))


DISBAND = ("解散", "散了", "凑不齐", "无人同行", "人数不足", "此行作罢", "集结超时", "已取消")
MENTION = re.compile(r"@(" + _LABEL + r")")


def prompt_seconds(segment: str, default: int = ROUND_WINDOW) -> int:
    m = SECONDS.search(segment)
    if not m:
        return default
    val = int(m[1]) * (60 if m[2] in ("分钟", "分") else 1)
    return val if 15 <= val <= 300 else default


def classify(text: str) -> str:
    """按字认起手：最先出现的那个字说了算；一个都没有回空串。"""
    hits = [(text.find(cue), answer) for answer, cues in CUES for cue in cues if cue in text]
    return min(hits)[1] if hits else ""


def choose_move(omen: str, learned: dict) -> str:
    """起手 → 出什么招；认不出回空串。learned = {起手: {实际招式: 次数}}，见过几种、没有一种过半也当认不出。"""
    seen = learned.get(omen) or {}
    if seen:
        truth = max(seen, key=seen.get)
        return truth if seen[truth] * 2 > sum(seen.values()) else ""
    return classify(omen)


def omen_of(segment: str) -> str:
    """回合提示里的起手描述：标题「】」后面 + 下面各行，去掉同时列了几种招的指令提示行和数字。"""
    lines = [line.strip() for line in segment.splitlines()]
    first = lines[0] if lines else ""
    if "】" in first:
        head = first.split("】", 1)[1]
    elif re.search(r"(起手|征兆|魔猿)[^：:]*[：:]", first):
        head = re.split(r"[：:]", first, maxsplit=1)[1]
    else:
        head = ""
    body = [re.sub(r"^(?:魔猿)?(?:起手|征兆)\s*[：:]\s*", "", line) for line in lines[1:]
            if line and sum(word in line for word in (*ANSWERS, "斩灵")) < 2]
    text = " ".join(part for part in (head, *body) if part)
    return re.sub(r"\s+", " ", re.sub(r"(凶性|元气)\D{0,3}\d+(\s*/\s*\d+)?", "", text)).strip()


def truth_of(segment: str) -> str:
    """回合结果里魔猿实际出的招 → 该怎么应对；认不出回空串。"""
    for pair in TRUTH.findall(segment):
        word = "".join(pair).lstrip(".")
        answer = word if word in ANSWERS else classify(word)
        if answer:
            return answer
    return ""


def party(text: str) -> set[str]:
    """消息里 @ 的那一队人（小写）；跳过结算奖励行，找不到回空集。"""
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped.startswith("@") and not stripped.startswith(("队伍：", "探队：", "成员：")):
            continue
        if SETTLE_LINE.match(stripped) or FULL_LINE.match(stripped):
            continue
        names = {name.lower() for name in MENTION.findall(stripped)}
        if names:
            return names
    return set()


def sword_owners(text: str) -> set[str]:
    """只认出鞘行的主人。页首可能同时点到全队。"""
    return {name.casefold() for name in re.findall(r"【斩灵】\s*@?([a-zA-Z0-9_]{1,32})(?=\s|的|[（(])", text)}


def last_round(text: str):
    """消息里最后一个回合提示的匹配；没有回 None。"""
    rounds = [m for m in ROUND.finditer(text) if "凶性" in text[m.start():] or "魔猿" in text[m.start():]]
    return rounds[-1] if rounds else None
