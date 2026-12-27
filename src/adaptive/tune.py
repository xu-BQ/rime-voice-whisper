"""Calibrate locally against fixed prompts. Save only noise statistics and numeric scores."""
import asyncio, os, time, sys, subprocess, tempfile, fcntl, json, re, threading
from pathlib import Path
import numpy as np
import desk
import soundpath as s
import jack
from contextlib import aclosing

ROOT=s.ROOT
REPORT=ROOT/'desk-scores.json'
PROMPTS=['请帮我打开电脑上的文件夹','明天上午九点我们开会','把声音调小一点','今天晚上我想早点休息','我现在正在测试语音输入']
class Stop(Exception):pass
def distance(x,y):
    prev=list(range(len(y)+1))
    for i,c in enumerate(x):
        cur=[i+1]
        for j,d in enumerate(y):cur.append(min(prev[j]+(c!=d),prev[j+1]+1,cur[-1]+1))
        prev=cur
    return prev[-1]
def assess(data,ref,rec,sp):
    x=np.frombuffer(data,'<i2').astype(float)
    y=re.sub(r'[^a-zA-Z0-9一-鿿]','',sp.transcribe(rec,data)).replace('9','九')
    return min(len(ref),distance(ref,y))
def band_stats(x):
    f=desk.fft_frames(x)
    vals=np.sqrt(np.sum(abs(f[:,desk.BAND,:])**2,axis=1))/desk.N
    return np.round(np.percentile(vals,[25,75,95],axis=0),2).tolist()
def score(quiet,samples,progress,stopped,save=True):
    import second_pass as sp
    rec=sp.recognizer()
    lag,positions=desk.estimate_delays(quiet,samples[:3])
    noise=band_stats(quiet)
    levels=[band_stats(x) for x in samples]
    report=dict(quiet=noise,levels=levels,lag=lag,positions=positions,errors={},lengths=list(map(len,PROMPTS)))
    scores=report['errors']
    pool=['classic','balanced','clear','focus','left','right']
    for i,style in enumerate(pool):
        progress(i,len(pool))
        power=desk.estimate_power(quiet,style,lag)
        errs=[]
        for k,x in enumerate(samples):
            if stopped():raise Stop
            data=desk.render(x,style,lag,power)
            errs.append(assess(data,PROMPTS[k],rec,sp))
        scores[style]=errs
    # Choose on three different whispers. A fourth phrase checks the choice.
    # Require normal speech not to regress by more than one character.
    acceptable=[k for k in pool if scores[k][4]<=scores['classic'][4]+1]
    preference={'balanced':0,'clear':1,'classic':2,'focus':3,'left':4,'right':5}
    def loss(k):
        return (sum(scores[k][:3]),max(scores[k][:3]),scores[k][4],preference[k])
    best=min(acceptable,key=loss)
    if scores[best][3]>scores['classic'][3]+1:best='classic'
    if (sum(scores[best][:4])>sum(scores['classic'][:4]) or
          (best in ('left','right') and sum(scores[best][:4])+2>sum(scores['balanced'][:4]))):
        best=min(['classic','balanced'],key=lambda k:(sum(scores[k][:4]),scores[k][4],preference[k]))
    report['selected']=best
    # Don't learn a noisy baseline when the user missed the cues.
    active=[max(np.array(row[2])/np.maximum(1,noise[1])) for row in levels]
    report['usable']=bool(sum(v>1.4 for v in active)>=2 and sum(scores[best][:4])<sum(map(len,PROMPTS[:4]))*.88)
    if stopped():raise Stop
    if save:
        if report['usable']:desk.save(best,lag,desk.estimate_power(quiet,best,lag))
        REPORT.write_text(json.dumps(report,ensure_ascii=False,indent=2))
    return report

async def collect(show,tick,stop):
    dev,label=s.choose("system")
    if dev!=s.HP or label!=jack.INTERNAL:
        raise s.MicError('当前未选中本机内置麦克风。')
    segments=[]
    started=time.monotonic()
    async with aclosing(desk.stream(dev,stop)) as stream:
        async def get():
            if stop(): raise Stop
            try:return await anext(stream)
            except StopAsyncIteration:raise Stop
        good=0
        while good<4:
            frame=await get()
            good=good+1 if desk.usable(frame) else 0
            if time.monotonic()-started>3:raise s.MicError('未收到内置麦克风的有效音频。')
        show('环境采样','先保持安静，双手离开键盘','马上开始耳语测试')
        for i in range(165):
            frame=await get()
            if i==60:ambient=[]
            if i>=60:ambient.append(frame)
            if i%5==0:tick(i/165,0)
        for k,prompt in enumerate(PROMPTS):
            volume='用平时的悄悄话读一遍' if k<4 else '最后一句，请用正常音量读一遍'
            show(f'第 {k+1} / 5 句  ·  {volume}',prompt,'现在可以说话，不用按右 Alt')
            frames=[]
            for i in range(300):
                frame=await get()
                frames.append(frame)
                if i%5==0:
                    tick(i/300,float(np.diff(frame.mean(1)).std()))
            segments.append(np.vstack(frames))
            if k<4:
                show('已收音','稍等，准备下一句','不用按键')
                for i in range(43):await get()
        if s.choose('system')!=(dev,jack.INTERNAL):raise s.MicError('麦克风发生切换，未保存此次校准。')
    return np.vstack(ambient),segments

def main():
    import gi
    gi.require_version('Gtk','3.0')
    from gi.repository import Gtk,GLib
    os.umask(0o077)
    win=Gtk.Window(title='内置麦克风 · 耳语校准')
    win.set_default_size(720,355)
    win.set_position(Gtk.WindowPosition.CENTER)
    win.set_keep_above(True)
    win.set_border_width(28)
    box=Gtk.Box(orientation=Gtk.Orientation.VERTICAL,spacing=18)
    win.add(box)
    top=Gtk.Label(xalign=0);big=Gtk.Label(xalign=0);hint=Gtk.Label(xalign=0)
    big.set_line_wrap(True);big.set_max_width_chars(36)
    bar=Gtk.ProgressBar()
    bar.set_show_text(True)
    actions=Gtk.Box(spacing=16)
    ok=Gtk.Button(label='开始校准')
    ok.set_size_request(210,48)
    ok.get_style_context().add_class('suggested-action')
    cancel=Gtk.Button(label='取消')
    actions.pack_end(ok,False,False,0);actions.pack_end(cancel,False,False,0)
    for w in [top,big,hint,bar,actions]:box.add(w)
    halted=threading.Event()
    active=False
    def tell(a,b,c):
        top.set_markup('<span size="15000">'+GLib.markup_escape_text(a)+'</span>')
        big.set_markup('<span size="23000" weight="bold">'+GLib.markup_escape_text(b)+'</span>')
        hint.set_text(c);bar.set_text('');bar.set_fraction(0)
        return False
    def tick(f,value):
        bar.set_fraction(min(1,f));bar.set_text(f'剩余 {max(1,round((1-f)*6))} 秒' if value else '请保持安静')
        return False
    def progress(i,n):
        tell('录音已结束 · 正在本机比较','正在比较第 %d / %d 种处理方式'%(i+1,n),'只保存校准参数和分数，不保存录音或转写。')
        bar.set_fraction((i+1)/n)
        return False
    def finish(msg):
        nonlocal active
        active=False
        if halted.is_set():Gtk.main_quit();return False
        tell(*msg)
        ok.hide();cancel.set_label('关闭')
        GLib.timeout_add_seconds(25,Gtk.main_quit)
        return False
    def work():
        try:
            with open(ROOT.parent/'rime-voice-speaker/record.lock','a') as lock:
                fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
                q,samples=asyncio.run(collect(lambda *a:GLib.idle_add(tell,*a),lambda *a:GLib.idle_add(tick,*a),halted.is_set))
            GLib.idle_add(tell,'录音已结束','正在加载本机识别模型','无需继续说话。')
            row=score(q,samples,lambda *a:GLib.idle_add(progress,*a),halted.is_set)
            if row['usable']:
                score1=sum(row['errors']['classic'][:4]);score2=sum(row['errors'][row['selected']][:4])
                msg=('本机校准完成','已选用'+desk.STYLES[row['selected']],f'四句耳语的本机转写差异共 {score1} → {score2} 字。日常听写使用在线模型。')
            else:msg=('尚未完成校准','耳语信号不足，已保留原设置','可在“语音输入设置”里重新校准。')
        except Stop:msg=('已停止','本次未保存','')
        except BlockingIOError:msg=('正在听写','请结束听写后再校准','')
        except s.MicError as e:msg=('校准未完成',str(e),'请检查系统声音设置。')
        except Exception as e:
            print(type(e).__name__,flush=True)
            msg=('校准未完成','保留原有参数','可关闭后重试。')
        GLib.idle_add(finish,msg)
    def begin(*args):
        nonlocal active
        active=True;ok.hide()
        tell('准备中','正在唤醒内置麦克风…','无需按右 Alt')
        threading.Thread(target=work,daemon=True).start()
    def abort(*args):
        halted.set()
        if active:cancel.set_sensitive(False)
        else:Gtk.main_quit()
        return True
    tell('约 40 秒  ·  本机完成，不上传、不保存录音','请保持平时坐在电脑前的距离','先安静 3 秒，接着按提示读 4 句悄悄话和 1 句正常音量。每句只读一遍。')
    ok.connect('clicked',begin);cancel.connect('clicked',abort);win.connect('delete-event',abort)
    win.show_all();win.present()
    Gtk.main()
if __name__=='__main__':main()
