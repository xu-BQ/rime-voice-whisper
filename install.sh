#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
umask 077
if [[ $EUID == 0 ]]; then echo '请在桌面终端用普通用户运行，不要给整个脚本加 sudo。'; exit 1; fi
state="$HOME/.local/state/rime-voice-whisper"
if [[ -e "$state" ]]; then echo '已有安装记录。请先按教程卸载。'; exit 1; fi
. /etc/os-release
[[ "$ID" == ubuntu && "$VERSION_ID" == 24.04 && $(uname -m) == x86_64 ]] || { echo '适用 Ubuntu 24.04 x86_64'; exit 1; }
echo '将安装依赖、IBus 引擎和当前用户的右 Alt 听写服务。请先结束听写。'
sudo apt-get install python3-gi python3-numpy python3-scipy gir1.2-gtk-3.0 gir1.2-ibus-1.0 ibus libxtst6 libnotify-bin pipewire-bin pipewire-pulse wireplumber alsa-utils gcc libc6-dev libpulse-dev
/usr/bin/python3 manage.py detect
stage=$(mktemp -d)
trap 'python3 -c "import shutil,sys; shutil.rmtree(sys.argv[1])" "$stage"' EXIT
/usr/bin/python3 prepare.py "$stage"
if ! dpkg-query -W -f='${Status}' rime-voice-ibus 2>/dev/null | grep -q 'install ok installed'; then
    sudo dpkg -i "$stage/rime-voice-ibus.deb"
    added=1
else
    [[ $(dpkg-query -W -f='${Version}' rime-voice-ibus) == 0.1.0 ]] || { echo '已安装其他版本的基础引擎，保留原版并停止。'; exit 1; }
    added=0
fi
if [[ ! -s "$HOME/.config/rime-voice/config.json" ]]; then
    echo '请填写自己的火山引擎认证信息。安装快捷键和重启 IBus 两项均请选 n。'
    /usr/bin/rime-voice setup
fi
rule=/etc/udev/rules.d/70-rime-voice-uaccess.rules
if [[ ! -e "$rule" ]]; then
    read -rp '右 Alt 需要当前座席的键盘事件读取权限，同一用户的其他程序也将有该权限。安装 udev 规则？[y/N] ' ans
    if [[ "$ans" != [yY] ]]; then echo '未安装键盘授权。没有现成权限时右 Alt 不可用。'; fi
else
    ans=n
fi
args=()
if wireplumber --version | grep -q '0\.4\.'; then
    read -rp '保持模拟麦克风硬件唤醒以减轻漏字？可能增加耗电 [Y/n] ' warm
    if [[ "$warm" != [nN] ]];then args+=(--awake); fi
fi
enabled=()
for u in rime-voice-hold rime-voice-final; do
    if systemctl --user is-enabled --quiet "$u" 2>/dev/null;then enabled+=("$u");fi
done
systemctl --user stop rime-voice-hold rime-voice-final 2>/dev/null || true
/usr/bin/python3 manage.py deploy --stage "$stage" "${args[@]}"
printf '%s\n' "${enabled[@]}" >"$state/previous"
if [[ $added = 1 ]];then touch "$state/base-added";fi
if [[ "$ans" == [yY] ]];then
    sudo install -m644 "system/${rule##*/}" "$rule"
    touch "$state/rule-added"
    sudo udevadm control --reload-rules
fi
systemctl --user daemon-reload
systemctl --user enable rime-voice-final rime-voice-hold
echo '安装完成。请重启电脑，然后在应用菜单打开「语音输入设置」做耳语校准。'
