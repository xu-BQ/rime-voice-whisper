"""16 kHz input for one push-to-talk session. No files, no open stream while idle."""
import asyncio, json, math, os, re, subprocess, time
from pathlib import Path
import numpy as np
import jack
from scipy.signal import butter, sosfilt

ROOT = Path(__file__).resolve().parent
USB = "alsa_input.usb-Yichip_USB-Audio-1.0-00.mono-fallback"
HP = "alsa_input.pci-0000_04_00.6.analog-stereo"
FRAME = 320
HPF = butter(8, 138, "highpass", fs=16000, output="sos")
WIN = np.sin(np.pi * (np.arange(FRAME*2)+.5)/(FRAME*2))
F = np.fft.rfftfreq(FRAME*2, 1/16000)
SHELF = np.interp(F, [0, 450, 1300, 2600, 4700, 6500, 8000], [1,1,1.07,1.22,1.25,1.08,.9])
class MicError(Exception): pass

def mic_options(*, prefer=False, enable=False, report=None, internal=False):
    try:
        things=json.loads(subprocess.check_output(["pw-dump"],timeout=.8,stderr=subprocess.DEVNULL))
        current=subprocess.check_output(["wpctl","inspect","@DEFAULT_AUDIO_SOURCE@"],text=True,timeout=.6,stderr=subprocess.DEVNULL)
        default=re.search(r'node\.name = "([^"]+)"',current)[1]
        by_id={i["id"]: i["info"] for i in things if i.get("info")}
        sources={}
        for i in by_id.values():
            p=i.get("props",{})
            if p.get("media.class")!="Audio/Source" or not p.get("node.name"): continue
            name=p["node.name"]
            vol=i.get("params",{}).get("Props",[{}])[0]
            label="系统话筒"
            if name==HP:
                dev=p.get('device.id')
                params=by_id.get(dev,{}).get('params',{})
                current=next((r for r in params.get('Route',[]) if r.get('direction')=='Input'),{})
                external=any(r.get('name')=='analog-input-mic' and r.get('available')=='yes'
                             for r in params.get('EnumRoute',[]))
                if internal and report is None and not external and current.get('name')=='analog-input-internal-mic':
                    state=dict(current=current,label=jack.INTERNAL)
                else:
                    state=jack.inspect(by_id.get(dev,{}),p.get("alsa.card"))
                if report is not None:report.update(state)
                if internal and state['current'].get('name')!='analog-input-internal-mic':
                    routes=by_id[dev]['params']['EnumRoute']
                    route=next(r for r in routes if r['name']=='analog-input-internal-mic')
                    if route.get('available')!='no' and route.get('devices'):
                        data={'index':route['index'],'device':route['devices'][0],'save':False}
                        subprocess.run(['pw-cli','set-param',str(dev),'Route',json.dumps(data)],
                                       check=True,timeout=1,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
                        time.sleep(.15)
                        return mic_options(report=report)
                if (prefer or enable) and jack.select(dev,state,enable):
                    return mic_options(report=report)
                label=state['label']
            elif name==USB: label="Type-C 耳机麦克风"
            elif name.startswith('alsa_input.usb-'): label="USB 麦克风"
            elif name.startswith('bluez_input'): label="蓝牙麦克风"
            sources[name]=(label,bool(vol.get('mute') or vol.get('softMute') or not max(vol.get('channelVolumes') or [1])))
        return default,sources
    except Exception as exc:
        raise MicError("暂时无法读取系统话筒，请检查声音设置。") from exc

def choose(mode="auto",options=None,*,preview=False):
    default,src=options or mic_options(prefer=mode in ("auto","jack") and not preview,internal=mode=="internal" and not preview)
    name=default if mode=="system" else HP
    if name==USB:
        raise MicError("已排除 Type-C 耳机输入。请选择 3.5 毫米或内置麦克风。")
    if name not in src:raise MicError("找不到所选的录音设备，请检查声音设置。")
    label,muted=src[name]
    if mode=="internal" and label!=jack.INTERNAL:
        raise MicError("未能切到内置麦克风，请在系统声音设置中检查输入。")
    if name==HP and label==jack.UNKNOWN:
        raise MicError("无法确认圆孔麦克风，本次未录音。")
    if mode=="jack" and label!=jack.EXTERNAL:
        raise MicError("未检测到 3.5 毫米领夹麦，本次未录音。")
    if muted:
        if label==jack.EXTERNAL:
            raise MicError("圆孔话筒已连接，当前静音。请在语音输入设置里启用。")
        raise MicError("麦克风已静音或音量为零，请在声音设置中检查输入设备。")
    return name,label

async def frames(device,stopped):
    if stopped(): return
    proc=await asyncio.create_subprocess_exec(str(ROOT/'input'),device, stdout=asyncio.subprocess.PIPE,
                                            stdin=asyncio.subprocess.DEVNULL,stderr=asyncio.subprocess.DEVNULL)
    try:
        start=time.monotonic()
        while not stopped():
            try:
                buf=await asyncio.wait_for(proc.stdout.readexactly(FRAME*2),.055)
            except asyncio.TimeoutError:
                if time.monotonic()-start>2: raise MicError("话筒没有返回音频，请检查连接。")
                continue
            except asyncio.IncompleteReadError:
                if not stopped(): raise MicError("录音设备已断开，请检查话筒后再试。")
                break
            start=time.monotonic()
            yield np.frombuffer(buf,'<i2').astype(float)
    finally:
        if proc.returncode is None:
            try: proc.terminate()
            except ProcessLookupError: pass
        await proc.communicate()

def pcm(x):
    return np.rint(np.clip(x,-31000,31000)).astype('<i2').tobytes()

class Enhance:
    """20 ms hop, overlap-add, mild stationary noise suppression. No speech gate."""
    def __init__(self):
        self.prev=np.zeros(FRAME)
        self.tail=np.zeros(FRAME)
        self.state=np.zeros((len(HPF),2))
        self.noise=None
        self.floor=None
        self.gain=None
        self.mask=np.ones(len(F))
        self.history=[]
        self.first=True
        self.rms=0.
        self.overloads=0
        self.total=0
    def process(self,x):
        self.overloads+=int(np.count_nonzero(abs(x)>32750))
        self.total+=len(x)
        y,self.state=sosfilt(HPF,x,zi=self.state)
        self.rms=float(y.std())
        z=np.fft.rfft(np.concatenate((self.prev,y))*WIN)
        self.prev=y
        power=abs(z)**2
        smooth=np.convolve(power,[.12,.22,.32,.22,.12],mode='same')
        if self.noise is None:
            self.noise=smooth*.45
            self.floor=smooth
        else:
            self.floor+=.35*(smooth-self.floor)
            self.noise+=np.where(self.floor<self.noise,.22,.005)*(self.floor-self.noise)
        ratio=self.noise/(smooth+1.e-7)
        mask=np.maximum(.38,1-.70*ratio)
        self.mask+=np.where(mask>self.mask,.75,.26)*(mask-self.mask)
        part=np.fft.irfft(z*SHELF*self.mask)*WIN
        out=self.tail+part[:FRAME]
        self.tail=part[FRAME:]
        if self.first:
            self.first=False
            return b''
        level=np.sqrt(np.mean(out**2))
        peak=max(1,np.max(abs(out)))
        self.history.append(level)
        if len(self.history)>24: self.history.pop(0)
        reference=max(level,sorted(self.history)[int(.78*len(self.history))])
        # Quiet signals get up to 41 dB of digital gain. A continuously varying
        # gain and a soft knee avoid pumping between syllables and hard clipping.
        target=min(112.,2850./max(reference,1.),28800./peak)
        old=target if self.gain is None else self.gain
        gain=old+(target-old)*(.78 if target<old else .095)
        self.gain=min(gain,30400./peak)
        curve=np.linspace(min(old,32200./peak),self.gain,FRAME)
        out*=curve
        a=np.abs(out)
        return pcm(np.where(a<=23500,out,np.sign(out)*(23500+7100*np.tanh((a-23500)/7100))))
    def flush(self):
        return self.process(np.zeros(FRAME))

async def record(device,stopped,sink,status,*,external_only=False):
    if not external_only:
        return await _capture(device,stopped,sink,status)
    # The built-in and jack inputs share one PipeWire name on this laptop.
    # Check the codec before opening and the physical jack before releasing
    # each block, so disconnecting never silently continues on the other mic.
    card=jack.hp_card()
    if device!=HP or not jack.plugged(card) or jack.actual(card)!=jack.EXTERNAL:
        raise MicError("未确认领夹麦接通，本次未录音。")
    pending=[]
    def checked_sink(data):
        if data:pending.append(data)
        if len(pending)>=5 or not data:
            if not jack.plugged(card):
                raise MicError("领夹麦已断开，已停止听写。")
            for block in pending:sink(block)
            pending.clear()
    result=await _capture(device,stopped,checked_sink,status)
    if jack.actual(card)!=jack.EXTERNAL:
        raise MicError("录音输入已改变，本次未写入。")
    checked_sink(b'')
    return result

async def _capture(device,stopped,sink,status):
    from contextlib import aclosing
    dsp=Enhance()
    startup=[]
    ready=False
    meter=0.
    start=time.monotonic()
    count=0
    async with aclosing(frames(device,stopped)) as stream:
        async for x in stream:
            if not ready:
                startup.append(x)
                if len(startup)>4: startup.pop(0)
                # Both devices can send an initial pop followed by ~0.5 s of zeros.
                # Only wait for the converter, never apply a speech threshold.
                if len(startup)<2 or any(v.std()<.65 for v in startup[-2:]):
                    if time.monotonic()-start<1.35: continue
                ready=True
                status('ready',0.)
                block=startup
                if len(block)>=3 and block[0].std()>5000 and block[1].std()<1:
                    block=block[1:]
                startup=[]
            else:
                block=[x]
            for frame in block:
                out=dsp.process(frame)
                if out:sink(out)
                meter=max(meter*.86,dsp.rms)
                count+=1
            if count%5==0: status('level',meter)
    if ready:
        out=dsp.flush()
        if out:sink(out)
    return dsp
