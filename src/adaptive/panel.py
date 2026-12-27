#!/usr/bin/python3
"""Local test and preferences for Rime Voice."""
import sys,os,json,threading,asyncio,time,tempfile,fcntl,math,re
from pathlib import Path
import gi
gi.require_version('Gtk','3.0')
from gi.repository import Gtk,GLib
from soundpath import ROOT,choose,record,MicError,mic_options,HP
import jack
sys.path[:0]=['/usr/lib/rime-voice',str(ROOT.parent/'rime-voice-speaker')]
import speech,gate,desk,subprocess

os.umask(0o077)
options=speech.settings()
win=Gtk.Window(title="语音输入 · 麦克风与纠错")
win.set_default_size(536,460)
win.set_position(Gtk.WindowPosition.CENTER)
win.set_border_width(20)
layout=Gtk.Box(orientation=Gtk.Orientation.VERTICAL,spacing=14)
win.add(layout)
def title(s):
    l=Gtk.Label(xalign=0)
    l.set_markup('<b>'+s+'</b>')
    return l
def note(s):
    l=Gtk.Label(label=s,xalign=0)
    l.set_line_wrap(True)
    l.set_max_width_chars(58)
    return l
def button(name,action):
    b=Gtk.Button(label=name)
    b.connect('clicked',action)
    return b
def gettext(v):
    b=v.get_buffer()
    return b.get_text(b.get_start_iter(),b.get_end_iter(),True)
def editor(page,initial,h=92):
    view=Gtk.TextView()
    view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
    view.set_left_margin(10);view.set_right_margin(10)
    view.set_top_margin(8);view.set_bottom_margin(8)
    view.get_buffer().set_text(initial)
    wrap=Gtk.ScrolledWindow()
    wrap.set_shadow_type(Gtk.ShadowType.IN)
    wrap.set_min_content_height(h)
    wrap.set_hexpand(True);wrap.set_vexpand(True)
    wrap.add(view)
    page.pack_start(wrap,True,True,0)
    return view
layout.add(title('按住右 Alt，等“可以说话”出现后再开口'))
tabs=Gtk.Notebook()
layout.pack_start(tabs,True,True,0)
def page(label):
    p=Gtk.Box(orientation=Gtk.Orientation.VERTICAL,spacing=10)
    p.set_border_width(16)
    tabs.append_page(p,Gtk.Label(label=label))
    return p
mic=page('麦克风')
mic.add(title('听写时使用'))
combo=Gtk.ComboBoxText()
for k,v in [('internal','只用电脑内置麦克风 · 耳语增强'),('auto','优先 3.5 毫米独立麦克风，未接通时用内置话筒'),('jack','只用 3.5 毫米独立麦克风，未接通就停止'),('system','跟随系统输入，排除Yichip Type-C 耳机')]:combo.append(k,v)
combo.set_active_id(options['话筒'])
mic.add(combo)
which=note('');mic.add(which)
ports=note('');mic.add(ports)
def refresh(*args):
    state={}
    internal=combo.get_active_id()=='internal'
    for w in (ports,controls):w.set_no_show_all(internal);w.set_visible(not internal)
    if not internal:controls.show_all()
    try:
        opts=mic_options(report=state)
        if not state:desc='没找到笔记本的模拟声卡'
        elif state.get("label")==jack.EXTERNAL:desc='独立麦克风已接通'
        elif state.get('detected'):desc='检测到麦克风，尚未切换到外接输入'
        elif state.get('headphones'):desc='仅检测到耳机触点，未检测到领夹麦'
        else:desc='没有检测到外接麦克风'
        ports.set_text('圆孔状态　'+desc)
        enable.set_sensitive(bool(state.get("detected")))
        desc=choose(combo.get_active_id(),opts,preview=True)[1]
        if internal:desc+='  ·  '+desk.STYLES[desk.profile()[0]]
        which.set_text('当前输入　'+desc)
    except MicError as e:which.set_text(str(e))
def activate(*args):
    try:
        state={}
        opts=mic_options(enable=True,report=state)
        if not state.get("detected"):raise MicError('未检测到麦克风，未更改输入音量。')
        choose('jack',opts,preview=True)
        refresh()
    except MicError as e:which.set_text(str(e))
controls=Gtk.Box(spacing=8)
controls.add(button('重新检测圆孔',refresh))
enable=button('启用圆孔麦克风并调到 25%',activate)
controls.add(enable)
mic.add(controls)
combo.connect('changed',refresh)
refresh()
recover=Gtk.CheckButton(label='在线识别为空或连接失败时，用本机模型复核')
recover.set_active(options['空结果本机复核'])
mic.add(recover)
def calibrate(b):
    if not combo.get_sensitive():return
    b.set_sensitive(False)
    child=subprocess.Popen([sys.executable,str(ROOT/'tune.py')])
    def waitchild():
        if child.poll() is None:return True
        b.set_sensitive(True);refresh()
        return False
    GLib.timeout_add(400,waitchild)
mic.add(button('内置麦克风耳语校准 · 约 40 秒',calibrate))
mic.add(Gtk.Separator())
mic.add(title('本机试音'))
mic.add(note('点击试音后，用平时的耳语说一句完整的话。不用按右 Alt。试音只在本机处理，不保存录音。'))
meter=Gtk.ProgressBar()
mic.add(meter)
report=note('试音使用本机备用模型，日常听写优先使用豆包。')
report.set_selectable(True)
quit_signal=threading.Event()
def update(phase,val):
    if phase=='ready':report.set_text('可以说话，试试“请打开我的文件夹”。')
    elif phase=='level':meter.set_fraction(max(0,min(1,(math.log10(max(1,val))-.55)/2.85)))
    elif phase=='busy':report.set_text('正在本机复核…')
    return False
async def test(mode):
    device,label=choose(mode)
    packets=[]
    end=time.monotonic()+6
    def status(phase,val):
        nonlocal end
        if phase=='ready':end=time.monotonic()+5
        GLib.idle_add(update,phase,val)
    def stopped():return quit_signal.is_set() or time.monotonic()>=end
    if label==jack.INTERNAL and device==HP:
        dsp=await desk.record(device,stopped,packets.append,status)
    else:
        dsp=await record(device,stopped,packets.append,status,external_only=mode=="jack")
    if quit_signal.is_set():return '已停止。'
    GLib.idle_add(update,'busy',0)
    text=await speech.offline(b''.join(packets),quit_signal.is_set)
    if dsp.overloads>.005*dsp.total:return '输入过载，请适当降低系统输入音量。'
    if not text:return label+'没有听清。请在安静环境下朝屏幕轻声咬字。'
    return label+'  ·  '+speech.correct(text,options)[:140]
def finish(msg):
    meter.set_fraction(0)
    report.set_text(msg)
    combo.set_sensitive(True)
    start.set_label('本机试音 5 秒')
    start.set_sensitive(True)
    refresh()
    return False
def work(mode):
    try:
        with open(gate.B/'record.lock','a') as lock:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            msg=asyncio.run(test(mode))
    except BlockingIOError:msg='普通听写或声纹录入正在进行，请稍后试音。'
    except MicError as e:msg=str(e)
    except Exception:msg='已停止。' if quit_signal.is_set() else '试音失败，请检查麦克风连接或本机模型。'
    GLib.idle_add(finish,msg)
def run(b):
    if not combo.get_sensitive():
        quit_signal.set();start.set_sensitive(False)
        return
    quit_signal.clear()
    refresh()
    report.set_text('正在唤醒，请稍候…')
    combo.set_sensitive(False)
    b.set_label('停止试音')
    threading.Thread(target=work,args=(combo.get_active_id(),),daemon=True).start()
start=button('本机试音 5 秒',run)
mic.add(start)
mic.add(report)
hot=page('常用词')
hot.add(title('让识别服务优先考虑这些词'))
hot.add(note('用逗号或换行分隔，可以保留英文名称里的空格。每次听写都会把这份词表交给原有的豆包语音识别服务。请勿填写隐私信息。'))
words=editor(hot,'，'.join(options['热词']))
hot.add(note('把最常用的词放在前面。清空词表即可关闭热词提示。'))
pairs=page('本机纠错')
pairs.add(title('直接替换反复听错的词'))
pairs.add(note('每行一组，写成“听错的词 => 正确写法”。例如“扣得克斯 => Codex”。只在本机替换，建议使用完整短语，避免误改同音字。'))
aliases=editor(pairs,'\n'.join(a+' => '+b for a,b in options['本机纠错'].items()))
pairs.add(note('只替换完全匹配的文字。删除对应行并保存即可取消。'))
footer=Gtk.Box(spacing=10)
layout.add(footer)
msg=note('保存后，下次听写生效。')
footer.pack_start(msg,True,True,0)
def save(b):
    global options
    try:
        terms=list(dict.fromkeys(t.strip() for t in re.split(r'[,，、\n]',gettext(words)) if t.strip()))
        if len(terms)>32 or any(len(k)>30 for k in terms):raise ValueError("最多填 32 个词，每个不超过 30 字。")
        changes={}
        for i,line in enumerate(gettext(aliases).splitlines()):
            if not line.strip():continue
            pair=[s.strip() for s in line.split('=>')]
            if len(pair)!=2 or not all(pair) or pair[0] in changes:raise ValueError(f"请检查纠错表第 {i+1} 行。")
            changes[pair[0]]=pair[1]
        new={'话筒':combo.get_active_id(),'热词':terms,'本机纠错':changes,'空结果本机复核':recover.get_active()}
        path=speech.SETTINGS
        with tempfile.NamedTemporaryFile('w',dir=path.parent,delete=False) as fp:
            json.dump(new,fp,ensure_ascii=False,indent=2)
        os.replace(fp.name,path)
        options=new
        msg.set_text('已保存，下次听写生效。')
        refresh()
    except ValueError as e:msg.set_text(str(e))
    except OSError:msg.set_text('保存失败，请检查配置目录。')
footer.add(button('关闭',lambda *_:win.destroy()))
save_button=button('保存设置',save)
save_button.get_style_context().add_class('suggested-action')
footer.add(save_button)
def destroy(*args):
    quit_signal.set()
    Gtk.main_quit()
win.connect('destroy',destroy)
if __name__=='__main__':
    win.show_all()
    Gtk.main()
