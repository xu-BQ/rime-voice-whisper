"""Small GTK3 configuration window."""

from __future__ import annotations

from .config import (
    ConfigError,
    RESOURCE_CONCURRENT_10,
    RESOURCE_CONCURRENT_20,
    RESOURCE_DURATION_10,
    RESOURCE_DURATION_20,
    config_path,
    load_config,
    save_config,
)
from .keys import keysym_from_name, normalize_shortcut

RESOURCES = [
    (RESOURCE_DURATION_20, "豆包流式语音识别 2.0（小时版，推荐）"),
    (RESOURCE_CONCURRENT_20, "豆包流式语音识别 2.0（并发版）"),
    (RESOURCE_DURATION_10, "豆包流式语音识别 1.0（小时版）"),
    (RESOURCE_CONCURRENT_10, "豆包流式语音识别 1.0（并发版）"),
]


def run_gui() -> int:
    import gi

    gi.require_version("Gtk", "3.0")
    try:
        gi.require_version("Gdk", "3.0")
    except Exception:
        pass
    from gi.repository import Gtk

    cfg = load_config(strict=False)

    class SetupWindow(Gtk.Window):
        def __init__(self):
            super().__init__(title="Rime Voice 语音输入设置")
            self.set_border_width(14)
            self.set_default_size(560, -1)
            self.set_position(Gtk.WindowPosition.CENTER)
            self.connect("destroy", Gtk.main_quit)

            grid = Gtk.Grid(column_spacing=10, row_spacing=8)
            self.add(grid)
            row = 0

            def add_label(text: str) -> None:
                nonlocal row
                label = Gtk.Label(label=text)
                label.set_halign(Gtk.Align.START)
                grid.attach(label, 0, row, 1, 1)
                row += 1

            def add_field(entry: Gtk.Entry, label: str) -> None:
                nonlocal row
                add_label(label)
                entry.set_hexpand(True)
                grid.attach(entry, 0, row, 2, 1)
                row += 1

            title = Gtk.Label()
            title.set_markup("<big><b>Rime Voice</b></big>")
            title.set_halign(Gtk.Align.START)
            grid.attach(title, 0, row, 2, 1)
            row += 1

            self.api_key = Gtk.Entry()
            self.api_key.set_visibility(False)
            self.api_key.set_placeholder_text("已设置，留空保持不变" if cfg.api_key else "火山引擎新版控制台的 X-Api-Key")
            add_field(self.api_key, "API Key（X-Api-Key）")

            add_label("识别资源")
            self.resource = Gtk.ComboBoxText()
            resources = list(RESOURCES)
            if cfg.resource_id not in [r[0] for r in resources]:
                resources.append((cfg.resource_id, cfg.resource_id))
            for rid, label in resources:
                self.resource.append(rid, label)
            self.resource.set_active_id(cfg.resource_id)
            grid.attach(self.resource, 0, row, 2, 1)
            row += 1

            self.endpoint = Gtk.Entry()
            self.endpoint.set_text(cfg.endpoint)
            add_field(self.endpoint, "接口地址")
            row_after_endpoint = row

            self.toggle = Gtk.Entry()
            self.toggle.set_text(cfg.shortcut_toggle)
            add_field(self.toggle, "切换式全局快捷键（按一下开始，再按结束）")

            self.hold = Gtk.Entry()
            self.hold.set_text(cfg.shortcut_hold)
            add_field(self.hold, "按住式全局快捷键（仅 X11 全局有效）")

            self.engine_key = Gtk.Entry()
            self.engine_key.set_text(cfg.engine_hold_key)
            add_field(self.engine_key, "语音引擎激活时的按住键（F9 等）")

            self.nonstream = Gtk.CheckButton.new_with_label("启用二遍识别（更准确，稍慢）")
            self.nonstream.set_active(cfg.enable_nonstream)
            grid.attach(self.nonstream, 0, row, 2, 1)
            row += 1
            self.punc = Gtk.CheckButton.new_with_label("启用标点")
            self.punc.set_active(cfg.enable_punc)
            grid.attach(self.punc, 0, row, 2, 1)
            row += 1
            self.itn = Gtk.CheckButton.new_with_label("启用数字/日期文本规范化（ITN）")
            self.itn.set_active(cfg.enable_itn)
            grid.attach(self.itn, 0, row, 2, 1)
            row += 1
            self.switch_back = Gtk.CheckButton.new_with_label("识别完成后自动切回原输入法")
            self.switch_back.set_active(cfg.auto_switch_back)
            grid.attach(self.switch_back, 0, row, 2, 1)
            row += 1

            self.status = Gtk.Label(label=f"配置文件: {config_path()}")
            self.status.set_line_wrap(True)
            self.status.set_halign(Gtk.Align.START)
            grid.attach(self.status, 0, row, 2, 1)
            row += 1

            buttons = Gtk.Box(spacing=8)
            save = Gtk.Button.new_with_label("保存")
            save.connect("clicked", lambda _b: self.save(False))
            save_install = Gtk.Button.new_with_label("保存并安装快捷键")
            save_install.connect("clicked", lambda _b: self.save(True))
            close = Gtk.Button.new_with_label("关闭")
            close.connect("clicked", lambda _b: self.destroy())
            buttons.pack_start(save, False, False, 0)
            buttons.pack_start(save_install, False, False, 0)
            buttons.pack_end(close, False, False, 0)
            grid.attach(buttons, 0, row, 2, 1)
            row += 1
            _ = row_after_endpoint

        def save(self, install: bool) -> None:
            try:
                new = load_config(strict=True)
                key = self.api_key.get_text().strip()
                if key:
                    new.api_key = key
                    new.auth_mode = "api_key"
                if not new.has_credentials():
                    raise ConfigError("请填写 API Key")
                new.resource_id = self.resource.get_active_id() or new.resource_id
                new.endpoint = self.endpoint.get_text().strip() or new.endpoint
                toggle = self.toggle.get_text().strip()
                hold = self.hold.get_text().strip()
                new.shortcut_toggle = normalize_shortcut(toggle) if toggle else ""
                new.shortcut_hold = normalize_shortcut(hold) if hold else ""
                if new.shortcut_toggle and new.shortcut_hold and new.shortcut_toggle == new.shortcut_hold:
                    raise ConfigError("切换式和按住式快捷键不能相同")
                engine_key = self.engine_key.get_text().strip()
                if engine_key:
                    keysym_from_name(engine_key)
                new.engine_hold_key = engine_key
                new.enable_nonstream = self.nonstream.get_active()
                new.enable_punc = self.punc.get_active()
                new.enable_itn = self.itn.get_active()
                new.auto_switch_back = self.switch_back.get_active()
                new.validate()
                path = save_config(new)
                messages = [f"已保存到 {path}"]
                if install:
                    from .shortcuts import install_shortcuts

                    messages.extend(install_shortcuts(new))
                self.status.set_text("\n".join(messages))
            except (ConfigError, ValueError) as exc:
                self.status.set_text(f"错误: {exc}")
            except Exception as exc:  # noqa: BLE001
                self.status.set_text(f"保存失败: {exc}")

    window = SetupWindow()
    window.show_all()
    Gtk.main()
    return 0
