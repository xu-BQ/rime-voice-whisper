# Rime Voice（中州韵语音输入）

给 Ubuntu 24.04 的 IBus + 中州韵（Rime）增加语音输入：

- 识别引擎：火山引擎 **豆包流式语音识别 2.0**（`volc.seedasr.sauc.duration`，也支持并发版/旧版资源）
- 识别过程中实时显示文字，结束后把最终文字直接输入到当前应用
- 识别完成后自动切回原来的输入法（默认是 `rime` 中州韵），不改动 Rime 的配置、词库和方案
- 支持两种触发方式：
  - **切换式**：按一下开始，持续听，再按一下结束（X11、Wayland 都支持）
  - **按住说**：按住期间听，松开结束（X11 全局支持；Wayland 可在语音输入法激活时按住 F9）
- 快捷键可配置，也可以同时设置多个；带图形配置界面和终端配置向导
- 不依赖额外的 Python 第三方包（WebSocket 客户端内置；录音使用系统自带的 `pw-record` / `parecord` / `arecord`）

> 设计说明：Rime 本身没有语音识别接口，所以这里做了一个和 Rime 并列的 IBus 语音引擎。
> 从使用感受上，它就像中州韵的“语音模式”：按快捷键临时切过去说话，文字上屏后自动切回中州韵。

## 版本要求

- Ubuntu 24.04（其他使用 IBus 的桌面/发行版通常也能用）
- IBus（GNOME 默认）
- Python 3 + `python3-gi` + `gir1.2-ibus-1.0`（Ubuntu 桌面默认已有）
- 录音后端之一：`pipewire-bin`（`pw-record`）、`pulseaudio-utils`（`parecord`）或 `alsa-utils`（`arecord`）
- 一个已开通“豆包流式语音识别 2.0”的火山引擎账号，以及 API Key
- 可选：`libnotify-bin`（错误提示）、`gir1.2-gtk-3.0`（图形配置界面）

## 安装

### 方式一：.deb 包（推荐给朋友）

构建脚本会生成 `build/rime-voice-ibus_0.1.0_all.deb`：

```bash
sudo apt install ./build/rime-voice-ibus_0.1.0_all.deb
rime-voice setup        # 终端配置向导
# 或者
rime-voice gui          # 图形配置界面（也可以在应用菜单搜索“Rime Voice 设置”）
```

如果装完后 `rime-voice doctor` 提示引擎未注册，注销重新登录一次，或者：

```bash
rime-voice setup        # 它会刷新 IBus 缓存并询问是否重启 IBus
```

### 方式二：当前用户安装（不需要 sudo）

```bash
./scripts/install-user.sh
~/.local/bin/rime-voice setup
```

当前用户安装时，组件放在 `~/.local/share/ibus/component/rime-voice.xml`，并通过
`~/.config/environment.d/50-rime-voice-ibus.conf` 让 IBus 找到它。首次使用如果引擎未出现，
需要注销重新登录（或按脚本最后打印的命令重启 IBus）。

## 配置火山引擎

在火山引擎控制台开通“豆包流式语音识别 2.0”，取得新版控制台的 **API Key**：

1. 打开 [火山引擎语音控制台](https://console.volcengine.com/speech/new/setting/apikeys?projectName=default) 创建 API Key。
2. 运行 `rime-voice setup` 或 `rime-voice gui`。
3. 认证方式选 **API Key（新版控制台）**，粘贴 Key；资源保持默认的
   `volc.seedasr.sauc.duration`（小时版）。
4. 保存后按快捷键即可使用。

也可以手动编辑 `~/.config/rime-voice/config.json`（权限 600）。凭据不会写入日志，也不会出现在
`rime-voice config` 的输出里（会打码）。

支持两种认证方式：

- `auth_mode: "api_key"`：新版控制台，`X-Api-Key`
- `auth_mode: "app_key"`：旧版控制台，App ID + Access Token

资源 ID（`resource_id`）可选：

| 服务 | 小时版 | 并发版 |
|---|---|---|
| 豆包流式语音识别 2.0（推荐） | `volc.seedasr.sauc.duration` | `volc.seedasr.sauc.concurrent` |
| 豆包流式语音识别 1.0 | `volc.bigasr.sauc.duration` | `volc.bigasr.sauc.concurrent` |

环境变量可用于临时覆盖配置：`VOLC_ASR_API_KEY`、`VOLC_ASR_APP_KEY`、`VOLC_ASR_ACCESS_KEY`、
`VOLC_ASR_RESOURCE_ID`、`VOLC_ASR_ENDPOINT`、`RIME_VOICE_CONFIG`。

## 使用

默认快捷键：

| 用途 | 默认值 | 说明 |
|---|---|---|
| 切换式全局快捷键 | `Alt+Space` | 按一下开始，再按一下结束；X11 / Wayland |
| 按住式全局快捷键 | `Alt_R`（右 Alt） | X11 专用；按住右 Alt 说话，松开结束 |
| 语音引擎内按住键 | `F9` | 语音输入法激活时按住 F9 说话；Wayland 可用 |

> `Alt+Space` 原本是 GNOME 的窗口菜单快捷键；安装 rime-voice 快捷键时会在
> `~/.config/rime-voice/gnome-overrides.json` 中记录原值并临时释放，移除快捷方式时会恢复。
> `Super+V` 被 GNOME 默认用作“通知列表”，不建议使用；按住式快捷键也不建议使用 `Super`，
> 因为 GNOME 可能在 Super 松开时弹出活动概览。默认的 `Alt_R` 是**右 Alt**，不会影响左 Alt
> 的常用快捷键；但按住说话期间右 Alt（AltGr）不会再传给其他程序。

### 切换式（推荐，X11 / Wayland 通用）

1. 光标放在任意能输入文字的地方。
2. 按 `Alt+Space`，出现“🎤 正在聆听…”。
3. 说话，文字会实时显示（预编辑）。
4. 再按一次 `Alt+Space`，最终文字上屏，自动切回中州韵。

### 按住说

- **X11（全局）**：按住右 Alt（`Alt_R`）说话，松开立即结束并上屏。由后台助手
  `rime-voice hotkey-daemon` 监听按键，首次安装时会自动启动并写入
  `~/.config/autostart/rime-voice-hotkey.desktop`，登录后自动运行。
- **Wayland 或想用引擎内按键**：把“语音输入 (Rime Voice)”加入系统输入法列表
  （设置 → 键盘 → 输入源 → 中文 → 语音输入 (Rime Voice)），切换到它后**按住 F9** 说话，
  松开结束；结束后会切回中州韵。也可以用全局切换式快捷键。

### 自定义快捷键

```bash
rime-voice shortcut install --toggle "<Alt>space" --hold "Alt_R" --engine-key F9
rime-voice shortcut remove
rime-voice shortcut status
```

也可以运行 `rime-voice gui` 修改。快捷键的格式是 `<Alt>space`、`Alt_R`（右 Alt）、`Alt_L`（左 Alt）、
`<Super>F9` 等。如果组合已被 GNOME 占用，安装时会提示并拒绝（`Alt+Space` 的窗口菜单冲突会自动处理）；
按住式快捷键若包含 `Super` 会给出警告。

修改配置后，按住式快捷键需要重新运行一次 `rime-voice shortcut install` 才会重启后台助手。

## 自检与测试

```bash
rime-voice doctor                 # 检查凭据、引擎注册、麦克风、快捷键助手
rime-voice test --seconds 5       # 用麦克风录 5 秒并打印识别结果
rime-voice test some.wav          # 测试 16kHz/16bit/单声道 WAV
rime-voice config                 # 显示配置（密钥打码）
```

日志：`~/.cache/rime-voice/engine.log`

## 常见问题

- **按快捷键没反应**：先运行 `rime-voice doctor`。确认 `rime-voice` 引擎已注册、当前会话是
  X11（按住式）或使用了切换式。若引擎未注册，运行 `ibus write-cache && ibus restart`，
  或注销重新登录。
- **HTTP 401 / 403**：API Key 或资源 ID 不对，或没有开通对应服务。错误通知会带 `logid`，
  可拿它到火山控制台查日志。
- **HTTP 404**：检查 `endpoint` 是否为 `wss://openspeech.bytedance.com/api/v3/sauc/bigmodel_async`。
- **没有识别到内容**：确认麦克风没有被静音（`wpctl status` / 系统设置里的输入设备），
  并运行 `rime-voice test --seconds 3` 测试。`rime-voice doctor` 会做一次麦克风探测。
- **切换式第二次按键无效**：如果焦点被切到别的窗口，按住式或引擎内按住键释放时可能需要
  在同一个输入窗口内；全局切换式快捷键由 GNOME 处理，不受焦点影响。
- **Wayland 下没有“按住式全局快捷键”**：这是 GNOME/Wayland 的限制（普通程序拿不到全局按键松开事件）。
  请使用切换式，或把语音输入法加入输入源后按住 F9。
- **识别慢/流量**：流式识别按音频时长计费。可以在设置里关闭“二遍识别”（`enable_nonstream`）
  以降低最终结果的等待时间；默认开启二遍识别是为了更准的最终文本。
- **旧版控制台**：在 `rime-voice setup` 里选择 AppID + AccessToken，或在配置中设置
  `auth_mode: "app_key"`、`app_key`、`access_key`。

## 已知限制

- 这是独立 IBus 引擎，不是 Rime 的 Lua/插件扩展；中州韵的输入体验和配置不受影响。
- 按住式全局快捷键在 Wayland 下不可用（见上）；X11 下使用 `ctypes + libX11`，不需要 root。
- 识别需要网络，依赖火山引擎服务；单次录音期间请勿切换窗口，以免文字提交到错误位置。
- 未实现静音自动停止（VAD）；用切换式或按住式手动结束。
- 目前主要面向 Ubuntu 24.04 GNOME + IBus。其他桌面只要 IBus 可用，切换式快捷键逻辑也可用；
  全局快捷键安装目前只自动支持 GNOME。

## 开发与测试

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -v
PYTHONPATH=src python3 -m rime_voice --help
./scripts/build-deb.sh
```

项目结构：

- `src/rime_voice/`：引擎、CLI、火山协议/WebSocket 客户端、录音、X11 按住助手
- `data/`：IBus 组件 XML、启动器、桌面入口
- `scripts/install-user.sh`：当前用户安装
- `scripts/build-deb.sh`：打包 .deb
- `tests/`：协议、WebSocket、mock ASR 测试
