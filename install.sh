#!/usr/bin/env bash
# 广寒界协同脚本 · 安装 / 更新（重复运行就是更新，不用重新登录）
#
#   curl -fsSL https://raw.githubusercontent.com/vivalavidafrench/guanghan-squad/main/install.sh | sudo bash
#
# 装好后用 guanghan 命令管理：sudo guanghan status | log | update | team | login | stop | start | uninstall
# 登录信息只存在这台机器的 /var/lib/guanghan，只有专用的 guanghan 用户能读。
set -Eeuo pipefail
umask 022

REPO="vivalavidafrench/guanghan-squad"
TELETHON="telethon==1.44.0"
# 自动测试时把所有文件装到这个目录下面；平时是空的
ROOT="${GUANGHAN_TEST_ROOT:-}"
TTY="${GUANGHAN_TEST_TTY:-/dev/tty}"
APP="$ROOT/opt/guanghan"
DATA="$ROOT/var/lib/guanghan"
UNIT="$ROOT/etc/systemd/system/guanghan.service"
COMMAND="$ROOT/usr/local/bin/guanghan"

info() { printf '\033[32m==>\033[0m %s\n' "$*"; }
die() { printf '\033[31m[x]\033[0m %s\n' "$*" >&2; exit 1; }
new_enough() { python3 -c 'import sys; sys.exit(sys.version_info < (3, 9))' 2>/dev/null; }
has_venv() { python3 -c 'import ensurepip, venv' 2>/dev/null; }

prepare() {
  [ -n "$ROOT" ] || [ "$(id -u)" = 0 ] || die "请用 root 运行：在 bash 前面加上 sudo"
  command -v systemctl >/dev/null || die "这台机器没有 systemd，装不了。请用 Ubuntu 22.04+ / Debian 11+ 之类的系统"
  if ! new_enough || ! has_venv; then
    info "安装 Python"
    if command -v apt-get >/dev/null; then
      apt-get update -qq && DEBIAN_FRONTEND=noninteractive apt-get install -y -qq python3 python3-venv >/dev/null
    elif command -v dnf >/dev/null; then
      dnf install -y -q python3 python3-pip >/dev/null
    fi
    new_enough || die "需要 Python 3.9 以上，这台机器是 $(python3 --version 2>&1 || echo '没有 Python')。请换 Ubuntu 22.04+ / Debian 11+"
    has_venv || die "缺少 python3-venv，请先装上再运行一次"
  fi
}

place_files() {
  info "下载程序"
  curl -fsSL "https://codeload.github.com/$REPO/tar.gz/refs/heads/main" -o "$NEW/code.tar.gz" || die "下载失败，检查这台机器能不能访问 GitHub"
  mkdir "$NEW/files"
  tar -xzf "$NEW/code.tar.gz" --strip-components=1 -C "$NEW/files" 2>/dev/null || die "下载的文件不完整，再运行一次"
  [ -f "$NEW/files/app/xiuxian_hub/squad/__main__.py" ] || die "下载的文件不完整，再运行一次"

  id guanghan >/dev/null 2>&1 || useradd --system -U --home-dir /var/lib/guanghan --shell /usr/sbin/nologin guanghan
  mkdir -p "$APP" "$(dirname "$UNIT")" "$(dirname "$COMMAND")"
  install -d -m 700 -o guanghan -g guanghan "$DATA"
  [ -x "$APP/venv/bin/python" ] || python3 -m venv "$APP/venv"
  info "安装 Telegram 组件（${TELETHON}）"
  "$APP/venv/bin/python" -m pip install --quiet --disable-pip-version-check "$TELETHON" || die "没装上 ${TELETHON}，检查这台机器能不能上网"

  systemctl stop guanghan >/dev/null 2>&1 || true
  rm -rf "$APP/app"
  mv "$NEW/files/app" "$APP/app"
}

write_unit() {
  cat > "$UNIT" <<UNIT
[Unit]
Description=Guanghan squad helper
Wants=network-online.target
After=network-online.target
StartLimitIntervalSec=0

[Service]
User=guanghan
WorkingDirectory=$APP/app
ExecStart=$APP/venv/bin/python -m xiuxian_hub.squad run --data $DATA --team $APP/team.json
Environment=PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PYTHONUTF8=1
Restart=always
RestartSec=15
RestartPreventExitStatus=2 3
NoNewPrivileges=yes
PrivateTmp=yes
PrivateDevices=yes
ProtectHome=yes
ProtectSystem=strict
ReadWritePaths=$DATA

[Install]
WantedBy=multi-user.target
UNIT
}

write_command() {                        # 先写好再换上：sudo guanghan update 时旧的那份正在运行
  cat > "$COMMAND.new" <<COMMAND
#!/usr/bin/env bash
# 广寒界协同脚本的管理命令
set -euo pipefail
APP="$APP" DATA="$DATA" UNIT="$UNIT"
INSTALLER="https://raw.githubusercontent.com/$REPO/main/install.sh"
COMMAND
  cat >> "$COMMAND.new" <<'COMMAND'
export PYTHONUTF8=1 PYTHONDONTWRITEBYTECODE=1
ask() { cd "$APP/app" && runuser -u guanghan -- "$APP/venv/bin/python" -m xiuxian_hub.squad "$1" --data "$DATA" --team "$APP/team.json"; }
[ "${1:-status}" = help ] || [ "$(id -u)" = 0 ] || [ -n "${GUANGHAN_TEST_ROOT:-}" ] || { echo "请用 root 运行：sudo guanghan ${1:-status}"; exit 1; }
case "${1:-status}" in
  status) echo "服务：$(systemctl is-active guanghan || true)"; ask status ;;
  log) journalctl -u guanghan -n 60 --no-pager -o cat "${@:2}" ;;
  stop) systemctl disable --now guanghan; echo "已停，重启机器也不会自己起来。恢复：sudo guanghan start" ;;
  start) systemctl enable --now guanghan; echo "已启动" ;;
  update) curl -fsSL "$INSTALLER" | bash ;;
  team)
    (cd "$APP/app" && "$APP/venv/bin/python" -m xiuxian_hub.squad team --team "$APP/team.json")
    chown root:guanghan "$APP/team.json"; chmod 640 "$APP/team.json"
    if [ -f "$DATA/login.session" ]; then systemctl restart guanghan; echo "已换上新队伍并重启"; fi ;;
  login)
    systemctl stop guanghan || true
    rm -f "$DATA"/login.session*
    rc=0
    (cd "$APP/app" && "$APP/venv/bin/python" -m xiuxian_hub.squad setup --data "$DATA" --team "$APP/team.json") || rc=$?
    chown -R guanghan:guanghan "$DATA" 2>/dev/null || true
    chmod 700 "$DATA" 2>/dev/null || true
    [ "$rc" -eq 0 ] || exit "$rc"
    systemctl enable --now guanghan && echo "已启动" ;;
  uninstall)
    read -r -p "会删掉脚本和这台机器上的登录信息，输入 yes 继续：" sure
    [ "$sure" = yes ] || exit 1
    systemctl disable --now guanghan || true
    rm -rf "$APP" "$DATA"; rm -f "$UNIT" "$0"; systemctl daemon-reload; userdel guanghan 2>/dev/null || true
    echo "已删除。再到手机 Telegram 的 设置 → 设备 里，把 guanghan-squad 那一项退出登录" ;;
  *) echo "用法：sudo guanghan status | log [-f] | update | team | login | stop | start | uninstall"; [ "${1:-}" = help ] ;;
esac
COMMAND
  chmod 755 "$COMMAND.new"
  mv -f "$COMMAND.new" "$COMMAND"
}

main() {
  trap 'die "第 ${LINENO} 行执行失败：${BASH_COMMAND}"' ERR
  prepare
  NEW="$(mktemp -d)"
  trap 'rm -rf "$NEW"' EXIT
  place_files
  write_unit
  write_command
  systemctl daemon-reload
  if ! "$COMMAND" status >"$NEW/state" 2>&1; then   # 第一次装，或者分工算法换了版本：要一份（新的）队伍口令
    if [ -f "$APP/team.json" ]; then tail -n 1 "$NEW/state"; else info "填队伍口令（带队或发口令的人私下给你的那一长串）"; fi
    "$COMMAND" team <"$TTY" || die "还没填好队伍口令。拿到后运行：sudo guanghan team，再运行：sudo guanghan login"
  fi
  if [ -f "$DATA/login.session" ] && [ -f "$DATA/login.json" ]; then
    systemctl enable --now guanghan >/dev/null 2>&1
    info "更新完成，已重新启动。看状态：sudo guanghan status"
  else
    info "登录 Telegram（只需要一次，信息只存在这台机器上）"
    "$COMMAND" login <"$TTY" || die "还没登录好。弄好后运行：sudo guanghan login"
    info "装好了。看状态：sudo guanghan status　看日志：sudo guanghan log -f"
  fi
}

# 放在最后一行才开始：用 curl 直接运行时，下载断在半路就什么都不做
main "$@"
