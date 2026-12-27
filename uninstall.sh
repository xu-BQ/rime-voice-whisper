#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
state="$HOME/.local/state/rime-voice-whisper"
[[ $EUID != 0 && -f "$state/files" ]] || { echo '请用原桌面用户运行，且须有安装记录。'; exit 1; }
rule=/etc/udev/rules.d/70-rime-voice-uaccess.rules
if [[ -f "$state/rule-added" ]] && cmp -s "system/${rule##*/}" "$rule"; then
    sudo mv "$rule" "$state/removed-udev-rule"
    sudo udevadm control --reload-rules
fi
if [[ -f "$state/base-added" ]]; then
    read -rp '是否也卸载本次新装的系统级 rime-voice-ibus？将影响所有用户 [y/N] ' remove
    if [[ "$remove" == [yY] ]];then sudo apt-get remove rime-voice-ibus;fi
fi
systemctl --user disable --now rime-voice-hold rime-voice-final
mapfile -t previous < "$state/previous" || true
/usr/bin/python3 manage.py restore
systemctl --user daemon-reload
for u in "${previous[@]}";do
    case "$u" in rime-voice-hold|rime-voice-final) systemctl --user enable "$u";; esac
done
echo '已保留个人配置与模型备份。请重启电脑。'
