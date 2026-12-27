import gi,math
gi.require_version('Gtk','3.0')
from gi.repository import Gtk,Gdk,GLib
w=Gtk.Window(type=Gtk.WindowType.POPUP)
w.set_title('Rime Voice Status')
w.set_accept_focus(False)
w.set_focus_on_map(False)
w.set_keep_above(True)
w.set_border_width(12)
box=Gtk.Box(orientation=Gtk.Orientation.VERTICAL,spacing=6)
w.add(box)
label=Gtk.Label()
label.set_size_request(346,-1)
box.add(label)
bar=Gtk.ProgressBar()
box.add(bar)
def update(phase,device="",level=0):
    if phase=='level':
        bar.set_fraction(max(0,min(1,(math.log10(max(1,level))-.55)/2.85)))
        return False
    msg={'opening':'正在唤醒，请稍等…','ready':'可以说话 · 松开右 Alt 结束',
         'final':'正在识别…','local':'正在本机复核…'}[phase]
    if phase=='ready':
        label.set_markup(GLib.markup_escape_text(device)+'   <span weight="bold" size="large" foreground="#16854b">可以说话</span> · 松开右 Alt 结束')
    else:label.set_text((device+'   ' if device else '')+msg)
    bar.set_fraction(0)
    d=Gdk.Display.get_default()
    monitor=d.get_primary_monitor() or d.get_monitor(0)
    r=monitor.get_workarea()
    w.show_all()
    bar.set_visible(phase in ('ready','opening'))
    w.resize(1,1)
    w.move(r.x+(r.width-w.get_preferred_width().natural_width)//2,r.y+56)
    if w.get_window():w.get_window().set_pass_through(True)
    return False
def attach(owner):
    def signal(session,phase,name,level):
        def deliver():
            if owner._session is session and (not owner._stop_requested or phase=='local'):
                update(phase,name,level)
            return False
        GLib.idle_add(deliver)
    owner._session.on_status=signal
def show(stop):update('final' if stop else 'opening')
def hide():w.hide()
