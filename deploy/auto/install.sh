#!/bin/bash
# Run from a reviewed checkout. Do not run the application interpreter as root.
set -euo pipefail
export PATH=/usr/sbin:/usr/bin:/sbin:/bin
umask 022
cd -- "$(dirname -- "${BASH_SOURCE[0]}")"

fail() {
    printf '安装已中止，%s\n' "$1" >&2
    exit 1
}

scripts=(controller.py worker.py source.py preflight.py health.py auth_form.py)
units=(pdd-release.service pdd-release.timer pdd-release-restore.service)
business=(pdd-dashboard.service pdd-native-web.service pdd-web-login.service
          pdd-operations-{daily,review,repair,backup}.{timer,service})
guarded=("${business[@]}" pdd-release.service)
verify_units() {
    # Check the incoming publisher alongside the actual host units. The main
    # checkout's legacy business templates do not include host credentials.
    systemd-analyze --system --man=no --generators=no verify "${units[@]/#/.\/}" "${business[@]}"
}
for file in "${scripts[@]}" "${units[@]}" restore.conf ../pages_release/release.py; do
    [[ -f "$file" && ! -L "$file" ]] || fail "安装文件缺失或异常 $file"
done

/usr/bin/python3 -I -B -c '
import sys
from pathlib import Path
if sys.version_info < (3, 10):
    sys.exit("系统 Python 需要 3.10 或更高版本")
for name in sys.argv[1:]:
    compile(Path(name).read_bytes(), name, "exec")
' "${scripts[@]}" ../pages_release/release.py

if [[ $# == 1 && $1 == --check ]]; then
    verify_units
    echo '发布器和主机业务单元检查通过，未修改服务'
    exit 0
fi
[[ $# == 0 && $EUID == 0 ]] || fail '请使用 sudo bash deploy/auto/install.sh 安装'
[[ -d /run/systemd/system ]] || fail '需要在已运行看板的 systemd 主机执行'
verify_units
command -v git >/dev/null || fail '缺少 Git，请安装 git 和 ca-certificates'
dpkg --compare-versions "$(git version | awk '{print $3}')" ge 2.30 || fail '请安装 Git 2.30 或更高版本'

user=pdd-dashboard
home=/var/lib/pdd-dashboard
app="$home/pdd-dashboard"
target=/usr/local/lib/pdd-release
[[ $(id -u "$user") =~ ^[1-9][0-9]*$ && $(id -g "$user") =~ ^[1-9][0-9]*$ ]] || fail '需要独立的 pdd-dashboard 用户和组'
[[ ! -L $home && ! -L $app && ! -L $target ]] || fail '应用、数据或发布器目录是符号链接'
[[ ! -e /var/lib/pdd-release-control/interrupted.json ]] || fail '上次发布仍在恢复，请先检查日志'
for unit in pdd-dashboard.service pdd-native-web.service pdd-web-login.service nginx.service; do
    systemctl is-active --quiet "$unit" || fail "请先检查现有服务 $unit"
done
[[ $(systemctl show -p WorkingDirectory --value pdd-native-web.service) == "$app" ]] ||
    fail '线上应用路径与预期不符'
for unit in pdd-dashboard.service pdd-native-web.service; do
    [[ $(systemctl show -p User --value "$unit") == "$user" ]] || fail "运行用户不符 $unit"
done

# The downloaded tree may be private to the operator. Use a public working directory.
(
    cd /
    runuser -u "$user" -- env -i PATH=/usr/bin:/bin HOME="$home" LANG=C.UTF-8 \
        "$app/.runtime/bin/python" -I -B - "$app" <<'PY'
import os
from pathlib import Path
import sys
app = Path(sys.argv[1])
if sys.version_info < (3, 11):
    sys.exit("看板运行环境需要 Python 3.11 或更新版本")
if not (app / "work/accounts/registry.db").is_file():
    sys.exit("缺少现有看板登记库，请核对应用路径")
for folder in [app.parent, app / "work", app / "outputs"]:
    if folder.is_symlink() or not folder.is_dir() or not os.access(folder, os.W_OK | os.X_OK):
        sys.exit(f"请核对 pdd-dashboard 的目录写权限 {folder}")
PY
)

if systemctl is-active --quiet pdd-release.timer; then
    fail '发布器已启用。更新发布器前请按文档暂停计时器'
fi
case "$(systemctl show -p ActiveState --value pdd-release.service)" in
    inactive|failed) ;;
    *) fail '发布器仍在运行或状态未知，请稍后重试' ;;
esac

gate="$target/maintenance.lock"
[[ ! -L "$gate" ]] || fail '维护锁不能为符号链接'
if [[ -e "$gate" ]]; then
    [[ -f "$gate" && $(stat -c '%u:%g:%a:%h' "$gate") == 0:0:644:1 ]] || fail '请核对维护锁权限'
fi
for unit in "${guarded[@]}"; do
    drop="/etc/systemd/system/$unit.d"
    guard="$drop/45-pdd-release-restore.conf"
    [[ ! -L "$drop" && ! -L "$guard" ]] || fail "启动恢复配置路径异常 $unit"
    if [[ -e "$guard" ]]; then
        [[ -f "$guard" ]] && cmp -s restore.conf "$guard" || fail "请先核对已有启动恢复配置 $unit"
    fi
done
install -d -o root -g root -m 0755 "$target"
# Do not replace an inode used by a running service.
[[ -e "$gate" ]] || install -o root -g root -m 0644 /dev/null "$gate"
install -o root -g root -m 0644 "${scripts[@]}" "$target/"
install -o root -g root -m 0644 ../pages_release/release.py "$target/restore_pages.py"
install -o root -g root -m 0644 "${units[@]}" /etc/systemd/system/
for unit in "${guarded[@]}"; do
    drop="/etc/systemd/system/$unit.d"
    [[ -d "$drop" ]] || install -d -o root -g root -m 0755 "$drop"
    install -o root -g root -m 0644 restore.conf "$drop/45-pdd-release-restore.conf"
done
systemctl daemon-reload
systemctl enable --now pdd-release.timer
echo '已启用自动检查，正在执行首次发布检查。源码发生变化时看板会短暂停服。'
status=0
systemctl start pdd-release.service || status=$?
journalctl -q --no-pager -u pdd-release.service -n 16
systemctl list-timers --no-pager pdd-release.timer
exit "$status"
