import sys,logging
import codex_paste
from pathlib import Path
sys.path.insert(0,str(Path.home()/'.local/share/rime-voice-adaptive'))
sys.path.insert(0,'/usr/lib/rime-voice')
from rime_voice import engine
from gi.repository import GLib
original_factory=engine._create_engine_class
def status(stop=None):
    try:
        import meter_ui as indicator
        if stop is None: indicator.hide()
        else: indicator.show(stop)
    except Exception:
        logging.exception('Voice indicator unavailable')
_rescue=None
_generation=0
def dismiss():
    global _rescue
    if _rescue:
        window,timer=_rescue
        _rescue=None
        GLib.source_remove(timer)
        window.destroy()

def offer_copy(text):
    # No transcript in the UI, logs or on disk. A click explicitly copies it.
    global _rescue
    from gi.repository import Gtk,Gdk
    dismiss()
    window=Gtk.Window(type=Gtk.WindowType.POPUP)
    window.set_accept_focus(False)
    window.set_focus_on_map(False)
    window.set_keep_above(True)
    button=Gtk.Button(label=f"已识别 {len(text)} 字  ·  未上屏？复制本次")
    button.set_can_focus(False)
    def copy(_):
        Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD).set_text(text,-1)
        dismiss()
    def expire():
        global _rescue
        _rescue=None
        window.destroy()
        return False
    button.connect("clicked",copy)
    window.add(button)
    display=Gdk.Display.get_default()
    area=(display.get_primary_monitor() or display.get_monitor(0)).get_workarea()
    window.show_all()
    window.move(area.x+(area.width-window.get_size().width)//2,area.y+56)
    _rescue=(window,GLib.timeout_add(8000,expire))

def final_only_factory():
    import gi
    gi.require_version("IBus","1.0")
    from gi.repository import IBus
    class FocusEngine(original_factory()):
        def do_process_key_event(self,keyval,keycode,state):
            # A standalone Alt release can move focus to the application menu.
            if (self._session is not None and self._cfg.shortcut_hold=="Alt_R"
                    and keyval==IBus.KEY_Alt_R and state & IBus.ModifierType.RELEASE_MASK):
                return True
            return super().do_process_key_event(keyval,keycode,state)
    cls=FocusEngine
    def preview(self,text):
        if text in ('🎤 正在聆听…','⏳ 正在识别…'):
            if not self._stop_requested:
                global _generation
                _generation+=1
                dismiss()
                self._voice_window=codex_paste.target()
            if not self._stop_requested and self._session is not None:
                import meter_ui
                meter_ui.attach(self)
            status(self._stop_requested)
    cls._show_preedit=preview
    set_recording=engine.controller.set_recording
    def recording(value):
        set_recording(value)
        if not value: status()
    engine.controller.set_recording=recording
    # Commit once without starting a temporary composition.
    def commit_final(self,value):
        text=value.get_text()
        generation=_generation
        def failed():
            if generation!=_generation:return
            try:offer_copy(text)
            except Exception:engine.logger.warning("copy button unavailable")
        window=getattr(self,"_voice_window",None)
        try:
            if window:
                if window!=codex_paste.target():
                    failed()
                    return
                if codex_paste.paste(window,text,failed):return
                # Clipboard checks can run a nested event loop.
                if window!=codex_paste.target():
                    failed()
                    return
            IBus.Engine.commit_text(self,value)
        except Exception:
            engine.logger.warning("commit failed")
            failed()
            return
        engine.logger.info("final commit sent length=%d",len(text))
    cls.commit_text=commit_final
    switch=cls._switch_engine
    def delayed(self,name):
        sid=self._session_id
        def restore():
            # Process a fresh press before switching away from the voice engine.
            engine.controller.drain()
            if self._session_id==sid and self._session is None and self._enabled:
                switch(self,name)
            return False
        GLib.timeout_add(220,restore)
        return False
    cls._switch_engine=delayed
    return cls
if __name__=='__main__':
    sys.path.insert(0,str(Path.home()/'.local/share/rime-voice-speaker'))
    from speech import Adaptive
    engine.VoiceSession=Adaptive
    engine._create_engine_class=final_only_factory
    raise SystemExit(engine.run_engine())
