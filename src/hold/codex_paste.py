import ctypes as c
from gi.repository import GLib
import logging
log=logging.getLogger('rime_voice.paste')
x=c.CDLL('libX11.so.6')
xt=c.CDLL('libXtst.so.6')
P=c.c_void_p
U=c.c_ulong
x.XOpenDisplay.argtypes=[c.c_char_p]
x.XOpenDisplay.restype=P
d=P(x.XOpenDisplay(None))
class ClassHint(c.Structure):
    _fields_=[('name',P),('cls',P)]
def target():
    if not d:return None
    win=U()
    x.XGetInputFocus(d,c.byref(win),c.byref(c.c_int()))
    if win.value<2:return None
    hint=ClassHint()
    if not x.XGetClassHint(d,win,c.byref(hint)):return None
    try:
        if hint.cls and c.string_at(hint.cls).lower() in {
                b'chatgpt', b'codex', b'google-chrome', b'chromium', b'wechat', b'wechatapp', b'weixin'}:
            return win.value
    finally:
        if hint.name:x.XFree(P(hint.name))
        if hint.cls:x.XFree(P(hint.cls))
    return None
def paste(window,text,on_failure=None):
    from gi.repository import Gtk,Gdk
    if not window or window!=target():return False
    cb=Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD)
    ok,atoms=cb.wait_for_targets()
    image=cb.wait_for_image() if ok and cb.wait_is_image_available() else None
    if ok and image is None and any(a.name().startswith(('image/', 'text/uri-list','application/')) for a in atoms):
        log.info('preserving non-text clipboard')
        return False
    old=cb.wait_for_text() if image is None else None
    if ok and atoms and old is None and image is None:return False
    if target()!=window:return False
    cb.set_text(text,-1)
    Gdk.Display.get_default().sync()
    def restore():
        if cb.wait_for_text()==text:
            if image is not None:cb.set_image(image)
            elif old is not None:cb.set_text(old,-1)
            else:cb.clear()
            if old is not None or image is not None:cb.store()
        return False
    def send():
        sent=False
        try:
            if cb.wait_for_text()==text and target()==window:
                ctrl=x.XKeysymToKeycode(d,0xffe3)
                v=x.XKeysymToKeycode(d,ord('v'))
                if ctrl and v:
                    # Always issue both releases, even if a press failed.
                    results=[xt.XTestFakeKeyEvent(d,key,pressed,U(0))
                             for key,pressed in [(ctrl,1),(v,1),(v,0),(ctrl,0)]]
                    x.XFlush(d)
                    sent=all(results)
        except Exception:
            log.warning('paste dispatch failed')
        if sent:
            log.info('paste dispatched length=%d',len(text))
            GLib.timeout_add(550,restore)
        else:
            try:restore()
            finally:
                if on_failure:on_failure()
        return False
    GLib.timeout_add(100,send)
    return True
