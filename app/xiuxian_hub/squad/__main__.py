"""命令行：``team`` 填队伍口令，``setup`` 登录一次，``run`` 常驻，``status`` 看状态。平时由 ``guanghan`` 命令代叫。"""
from __future__ import annotations

import argparse
import asyncio
import getpass
import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Any

from ..games.expeditions import NAMES as SPIRIT_NAMES
from .agent import Agent, Msg, check_team, clean_name, decode_team

EXIT_NEEDS_LOGIN, EXIT_BAD_TEAM = 2, 3
NO_SUMMON_CHAT = "这个号没进召集小群，灵界三本不会自动跟。进群后运行：sudo guanghan start"
LOGIN_CHECK = 600.0             # 登录被踢掉时 Telegram 不会通知，隔一会儿自己问一次


def log(text: str) -> None:
    print(time.strftime("%m-%d %H:%M:%S ", time.gmtime(time.time() + 8 * 3600)) + text, flush=True)


class Store:
    """状态和登录信息都放在 ``data`` 目录，只有本用户能读。"""

    def __init__(self, folder: Path, *, private: bool = True) -> None:
        self.folder = folder
        folder.mkdir(parents=True, exist_ok=True)
        if private:
            os.chmod(folder, 0o700)

    def read(self, name: str) -> dict[str, Any]:
        try:
            return json.loads((self.folder / name).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def write(self, name: str, value: dict[str, Any]) -> None:
        draft = self.folder / (name + ".new")
        with open(os.open(draft, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as handle:
            json.dump(value, handle, ensure_ascii=False, indent=1)
        os.replace(draft, self.folder / name)

    def load(self) -> dict[str, Any]:
        return self.read("state.json")

    def save(self, state: dict[str, Any]) -> None:
        self.write("state.json", state)


def chat_ref(value: str) -> Any:
    text = value.strip()
    if re.fullmatch(r"-?\d+", text):
        return int(text)
    if re.search(r"t\.me/(?:\+|joinchat/)", text):    # 邀请链接要整条交给 Telethon
        return text
    return re.sub(r"^https?://t\.me/", "", text).split("/")[0]


class TelegramPort:
    """把 Telethon 的消息换成 ``Msg``，并负责往游戏群发话。"""

    def __init__(self, client: Any, team: dict[str, Any]) -> None:
        self.client, self.team = client, team
        self.official = re.compile(team["official_bot_pattern"], re.IGNORECASE)
        self.official_ids = set(team["official_ids"])
        self.peers: dict[int, Any] = {}
        self.topics: dict[int, int] = {}
        self.chat_ids: list[int] = []                # 游戏群
        self.summon_id = 0                           # 召集小群：只听，不在里面说话

    @property
    def listen_ids(self) -> list[int]:
        return list(self.peers)

    async def resolve(self) -> list[str]:
        """找到队伍文件里的游戏群；返回没找到的。"""
        from telethon import utils
        await self.client.get_dialogs()              # 数字 id 的群要先在对话列表里见过
        missing = []
        for index, ref in enumerate(self.team["chats"]):
            try:
                entity = await self.client.get_entity(chat_ref(ref))
            except Exception:  # noqa: BLE001 - 没进群 / 打错字都一样：提示去进群
                missing.append(ref)
                continue
            peer_id = int(utils.get_peer_id(entity))
            self.peers[peer_id] = await self.client.get_input_entity(entity)
            self.chat_ids.append(peer_id)
            if index == 0 and self.team["topic_id"]:  # 只有主群分话题
                self.topics[peer_id] = self.team["topic_id"]
        if self.team["summon_chat"]:
            try:
                entity = await self.client.get_entity(chat_ref(self.team["summon_chat"]))
                self.summon_id = int(utils.get_peer_id(entity))
                self.peers.setdefault(self.summon_id, await self.client.get_input_entity(entity))
            except Exception:  # noqa: BLE001 - 没进小群只影响灵界三本
                self.summon_id = 0
        return missing

    async def convert(self, raw: Any) -> Msg:
        try:
            sender = await raw.get_sender()
        except Exception:  # noqa: BLE001 - 拿不到发送者就当普通消息
            sender = None
        name, sender_id = str(getattr(sender, "username", "") or ""), int(raw.sender_id or 0)
        official = sender_id in self.official_ids or bool(getattr(sender, "bot", False) and self.official.fullmatch(name))
        date = raw.date.timestamp() if raw.date else time.time()
        edited, reply = getattr(raw, "edit_date", None), raw.reply_to
        topic = (getattr(reply, "reply_to_top_id", None) or getattr(reply, "reply_to_msg_id", None)) if getattr(reply, "forum_topic", False) else 0
        return Msg(
            id=int(raw.id), chat_id=int(raw.chat_id or 0), text=str(raw.raw_text or ""), sender_id=sender_id,
            sender_username=name, is_official=official, forwarded=raw.fwd_from is not None,
            reply_to_msg_id=getattr(reply, "reply_to_msg_id", None), top_id=int(topic or 0), date=date,
            posted=edited.timestamp() if edited else date)

    async def send(self, chat_id: int, text: str, *, reply_to: int | None = None) -> int:
        sent = await self.client.send_message(       # 纯文本发：用户名里的下划线不能被当成格式
            self.peers[chat_id], text, reply_to=reply_to or self.topics.get(chat_id), parse_mode=None, link_preview=False)
        return int(sent.id)

    async def recent(self, chat_id: int, *, min_id: int = 0, limit: int = 100, oldest_first: bool = False) -> list[Msg]:
        return [await self.convert(raw) async for raw in
                self.client.iter_messages(self.peers[chat_id], limit=limit, min_id=max(0, min_id), reverse=oldest_first)]


def make_client(store: Store, login: dict[str, Any]) -> Any:
    from telethon import TelegramClient
    return TelegramClient(str(store.folder / "login"), int(login["api_id"]), str(login["api_hash"]), connection_retries=None,
                          retry_delay=5, flood_sleep_threshold=60, device_model="guanghan-squad")


def why_not(me: str, team: dict[str, Any]) -> str:
    """这个号能不能在这里跑；不能就说明原因。"""
    if me not in {*team["captains"], *team["members"]}:
        return f"@{me or '（没有用户名）'} 不在队伍名单里。请用名单里的号登录，或让发口令的人把你加进名单，拿到新口令后运行：sudo guanghan team"
    if me in team["hub"]:
        return f"@{me} 已经由寶典自动操作，再装一份会重复发指令，这个号不用装。"
    return ""


async def server_offset(client: Any) -> float:
    """Telegram 服务器时间和本机差几秒：VPS 的钟不准时，限时和召集卡的新旧都会判错。"""
    from telethon.tl.functions.help import GetConfigRequest
    try:
        return (await client(GetConfigRequest())).date.timestamp() - time.time()
    except Exception:  # noqa: BLE001 - 拿不到就信本机的钟
        return 0.0


def _read_secret(prompt: str) -> str:
    return getpass.getpass(prompt) if sys.stdin.isatty() else input(prompt)


async def setup(store: Store, team: dict[str, Any]) -> int:
    login = store.read("login.json")
    if not login.get("api_id"):
        print("先到 https://my.telegram.org/apps 用自己的号登录，新建一个应用（名字随便填），把下面两项抄过来。")
        api_id = input("api_id：").strip()
        if not api_id.isdigit():
            print("api_id 是一串数字，检查后再试。再运行一次：sudo guanghan login")
            return EXIT_NEEDS_LOGIN
        api_hash = _read_secret("api_hash（输入时不显示）：").strip()
        login = {"api_id": api_id, "api_hash": api_hash}
        if not (login["api_id"].isdigit() and login["api_hash"]):
            print("api_id 是一串数字，api_hash 是一串字母和数字，两项都要填。再运行一次：sudo guanghan login")
            return EXIT_NEEDS_LOGIN
    client = make_client(store, login)
    try:
        await client.start(phone=lambda: input("手机号（带国家码，例如 +86…）："), code_callback=lambda: input("Telegram 发来的验证码："),
                           password=lambda: _read_secret("两步验证密码（没设就不会问，输入时不显示）："))
    except Exception as exc:  # noqa: BLE001 - 号码、验证码、api_id 抄错都走这里：说清楚，不甩一屏报错
        await client.disconnect()
        print(f"没登录成功：{exc or type(exc).__name__}\n再运行一次：sudo guanghan login")
        return EXIT_NEEDS_LOGIN
    store.write("login.json", login)                 # 登录成功才记：抄错了下次重新问
    try:
        me = clean_name((await client.get_me()).username)
        if problem := why_not(me, team):
            await client.log_out()                   # 用不上的号不留登录
            print(problem)
            return EXIT_BAD_TEAM
        port = TelegramPort(client, team)
        missing = await port.resolve()
        if missing:
            print(f"这个号还没进这些游戏群：{'、'.join(missing)}。进群后运行：sudo guanghan start")
        if not port.chat_ids:
            return EXIT_BAD_TEAM
        if team["summon_chat"] and not port.summon_id:
            print(NO_SUMMON_CHAT)
        print(Agent(team, me, port, store, log=log).summary())
        return 0
    finally:
        await client.disconnect()
        for path in store.folder.glob("login.session*"):
            os.chmod(path, 0o600)


async def run(store: Store, team: dict[str, Any]) -> int:
    from telethon import events
    from telethon.errors import AuthKeyError, UnauthorizedError
    login = store.read("login.json")
    if not login.get("api_id"):
        log("还没登录：运行 sudo guanghan login")
        return EXIT_NEEDS_LOGIN
    client = make_client(store, login)
    await client.connect()
    try:
        if not await client.is_user_authorized():
            log("登录已失效：运行 sudo guanghan login")
            return EXIT_NEEDS_LOGIN
        me = clean_name((await client.get_me()).username)
        port = TelegramPort(client, team)
        missing = await port.resolve()
        if problem := why_not(me, team) or ("" if port.chat_ids else f"@{me} 没进队伍文件里的任何一个游戏群"):
            log(problem)
            return EXIT_BAD_TEAM
        if missing:
            log(f"没进这些游戏群，只看其余的：{'、'.join(missing)}")
        if team["summon_chat"] and not port.summon_id:
            log(NO_SUMMON_CHAT)
        offset = await server_offset(client)
        if abs(offset) > 5:
            log(f"本机时钟和 Telegram 差 {offset:+.0f} 秒，按 Telegram 的时间走")
        agent = Agent(team, me, port, store, log=log, clock=lambda: time.time() + offset)

        async def on_event(event: Any) -> None:
            agent.feed(await port.convert(event.message))
        client.add_event_handler(on_event, events.NewMessage(chats=port.listen_ids))
        client.add_event_handler(on_event, events.MessageEdited(chats=port.listen_ids))
        await agent.catch_up()
        log(agent.summary())
        checked = time.time()
        while True:
            try:
                lost = not client.is_connected()
                if lost:
                    log("和 Telegram 的连接断了，重连")
                    await client.connect()
                if lost or time.time() - checked > LOGIN_CHECK:
                    checked = time.time()
                    if await client.get_me() is None:    # 在手机上踢掉了这台设备：停下来，不反复重试
                        log("登录已失效：运行 sudo guanghan login")
                        return EXIT_NEEDS_LOGIN
                if lost:
                    await agent.catch_up()
                await agent.tick()
            except (AuthKeyError, UnauthorizedError):
                log("登录已失效：运行 sudo guanghan login")
                return EXIT_NEEDS_LOGIN
            except Exception as exc:  # noqa: BLE001 - 断线重连期间的错误不该退出
                log(f"出错，稍后再试：{type(exc).__name__}: {exc}")
            await asyncio.sleep(2)
    finally:
        await client.disconnect()


def enter_team(path: Path) -> int:
    """粘贴队伍口令，认得出来才覆盖旧的。"""
    for _ in range(3):
        try:
            team = decode_team(input("粘贴队伍口令，按回车："))
        except EOFError:
            break
        except ValueError as exc:
            print(exc)
            continue
        Store(path.parent, private=False).write(path.name, team)
        print(f"带队：{'、'.join(team['captains'])}；队友：{'、'.join(team['members']) or '（没填）'}")
        return 0
    return EXIT_BAD_TEAM


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="guanghan", description="灵界副本协同脚本")
    parser.add_argument("action", choices=("team", "setup", "run", "status"))
    parser.add_argument("--data", type=Path, default=Path("data"))
    parser.add_argument("--team", required=True, type=Path)
    args = parser.parse_args(argv)
    if args.action == "team":
        return enter_team(args.team)
    try:
        team = check_team(json.loads(args.team.read_text(encoding="utf-8")))
    except (OSError, ValueError) as exc:
        print(f"队伍信息有问题：{exc}", file=sys.stderr)
        return EXIT_BAD_TEAM
    store = Store(args.data)
    if args.action == "status":
        state = store.load()
        week, run_ = state.get("week") or {}, state.get("run")
        room = (state.get("spirit") or {}).get("room")
        print(f"本周有奖已用 {week.get('used', 0)}/2；" + (f"正在打 {run_['captain']} 的局，第 {run_['segment']}/3 段" if run_
                                                           else f"正在跟 {room['captain']} 的{SPIRIT_NAMES[room['kind']]}" if room else "现在没有局"))
        return 0
    try:
        return asyncio.run(setup(store, team) if args.action == "setup" else run(store, team))
    except KeyboardInterrupt:
        return 130
    except EOFError:
        print("\n没有读到输入，先停在这里。再运行一次：sudo guanghan login")
        return EXIT_NEEDS_LOGIN


if __name__ == "__main__":
    raise SystemExit(main())
