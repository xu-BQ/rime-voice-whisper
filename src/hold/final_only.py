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
def final_only_factory():
    cls=original_factory()
    def preview(self,text):
        if text in ('🎤 正在聆听…','⏳ 正在识别…'):
            if not self._stop_requested:self._voice_window=codex_paste.target()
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
    # Start composition only when the complete result is available.
    from gi.repository import IBus
    def commit_final(self,value):
        text=value.get_text()
        window=getattr(self,"_voice_window",None)
        if window:
            if window!=codex_paste.target():
                engine.notify("焦点已改变，未粘贴听写结果。")
                return
            if codex_paste.paste(window,text):return
        self.update_preedit_text_with_mode(value,len(text),True,IBus.PreeditFocusMode.CLEAR)
        IBus.Engine.commit_text(self,value)
        self.update_preedit_text(IBus.Text.new_from_string(""),0,False)
        engine.logger.info("final commit sent length=%d",len(text))
    cls.commit_text=commit_final
    switch=cls._switch_engine
    def delayed(self,name):
        sid=self._session_id
        def restore():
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
