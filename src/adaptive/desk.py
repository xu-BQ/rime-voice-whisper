"""Two-channel 16 kHz close-to-screen dictation. All speech is processed in memory."""
import asyncio, os, json
from pathlib import Path
import numpy as np
from scipy.signal import sosfilt,sosfilt_zi
import soundpath as snd

N=snd.FRAME
WIN=snd.WIN
F=snd.F
BAND=(F>=400)&(F<=5700)
PROFILE=Path.home()/'.config/rime-voice/内置麦克风校准.json'
STYLES={'balanced':'双麦均衡','clear':'双麦轻声','focus':'双麦抑噪','left':'左声道','right':'右声道','classic':'原有增强'}
COMMON=np.array([.07,.15,.17,.22,.17,.15,.07])
def smooth(v):
    return np.convolve(v,COMMON,mode='same')
def profile():
    try:
        data=json.loads(PROFILE.read_text())
        if data['style'] not in STYLES or not -4<=data['lag']<=4:raise ValueError
        power=np.asarray(data['power'],dtype=float)
        if power.shape!=F.shape or np.min(power)<0 or not np.all(np.isfinite(power)):raise ValueError
        return data['style'],data['lag'],power
    except (ValueError,OSError,KeyError,TypeError):return 'balanced',0,None

def save(style,lag,power):
    import tempfile
    with tempfile.NamedTemporaryFile(mode='w',dir=PROFILE.parent,delete=False) as f:
        json.dump(dict(style=style,lag=float(lag),power=np.round(power,3).tolist()),f)
    os.replace(f.name,PROFILE)

def fft_frames(x):
    y=sosfilt(snd.HPF,x,axis=0)
    y=y[:len(y)//N*N].reshape(-1,N,2)
    pairs=np.concatenate([y[:-1],y[1:]],axis=1)
    return np.fft.rfft(pairs*WIN[None,:,None],axis=1)

def estimate_delays(noise,samples):
    # GCC-PHAT on active time-frequency bins. Low confidence selects broadside.
    noise_psd=np.median(abs(fft_frames(noise))**2,axis=0)/.69+1.
    delays=[]
    lags=np.arange(-4,4.01,.25)
    shifts=np.exp(-2j*np.pi*lags[:,None]*F[BAND][None,:]/16000)
    for x in samples:
        v=fft_frames(x)
        w=np.minimum(abs(v)**2/noise_psd,25).min(axis=2)
        w=np.clip((w-3)/12,0,1)*BAND[None,:]
        v=v[:,:,0]*v[:,:,1].conj()
        cross=np.sum(w*v/(1e-8+abs(v)),axis=0)
        corr=(shifts@cross[BAND]).real/max(1,w.sum())
        if corr.max()>.27 and w.sum()>60:delays.append(float(lags[np.argmax(corr)]))
    if len(delays)<2 or np.ptp(delays)>1:return 0.,delays
    return float(np.median(delays)),delays

def weights(style,lag):
    if style=='left':return np.ones(len(F)),np.zeros(len(F))
    if style=='right':return np.zeros(len(F)),np.ones(len(F))
    if style=='classic':lag=0
    # Symmetric fractional delay, preserving a common time reference.
    a=.5*np.exp(-1j*np.pi*lag*F/16000)
    return a,a.conj()
def estimate_power(quiet,style,lag):
    a,b=weights(style,lag)
    z=fft_frames(quiet)
    p=abs(z[:,:,0]*a+z[:,:,1]*b)**2
    return smooth(np.median(p,axis=0)/.69)
def usable(x):
    # Reject rail lock and startup zeroes but never gate a quiet syllable.
    return bool(np.max(x.std(0))>.6 and np.mean(abs(x)>32750)<.30 and
                np.max(np.abs(x.mean(0)))<27000)

class ArrayProcessor:
    def __init__(self,style,lag,power):
        self.style=style
        self.a,self.b=weights(style,lag)
        self.baseline=snd.Enhance() if style=='classic' else None
        self.prev=np.zeros((N,2))
        self.state=np.zeros((len(snd.HPF),2,2))
        self.tail=np.zeros(N)
        self.gain=0.
        self.mask=np.ones(len(F))
        self.noise=power.copy() if power is not None else None
        self.track=None
        self.first=True
        self.total=0
        self.overloads=0
        self.rms=0.
        self.peak_ref=0.
        self.opening_noise=None if self.noise is None else self.noise.copy()
        self.opening_peak=0.
        self.opening_quiet=0
        self.before_spike=None
        self.recovery=0
        if style=='balanced':
            self.minimum,self.strength=.45,.82
            self.eq=np.interp(F,[0,150,300,700,1800,3600,5600,7600],[.43,.60,.89,1,1.15,1.24,1.17,.84])
        else:
            self.minimum,self.strength=(.19,1.10) if style=='focus' else (.32,.94)
            self.eq=np.interp(F,[0,150,250,450,800,1700,3100,5200,6900,8000],[.11,.18,.39,.69,1,1.22,1.4,1.28,1,.54])
    def process(self,x):
        if self.baseline:
            out=self.baseline.process(x.mean(1))
            self.overloads,self.total,self.rms=self.baseline.overloads,self.baseline.total,self.baseline.rms
            return out
        self.total+=x.size
        self.overloads+=int((abs(x)>=32750).sum())
        y,self.state=sosfilt(snd.HPF,x,axis=0,zi=self.state)
        spect=np.fft.rfft(np.vstack((self.prev,y))*WIN[:,None],axis=0)
        self.prev=y
        s=spect[:,0]*self.a+spect[:,1]*self.b
        spec=smooth(abs(s)**2)
        if self.noise is None:self.noise=spec*.48
        if self.track is None:self.track=spec.copy()
        self.track+=.43*(spec-self.track)
        # Update the noise floor slowly under speech, faster in quiet bands.
        self.noise+=np.where(self.track<self.noise,.10,.008)*(np.minimum(self.track,self.noise*4+10)-self.noise)
        ratio=self.noise/(.68*spec+.32*self.track+1)
        m=np.clip(1-self.strength*ratio,self.minimum,1)
        self.mask+=np.where(m>self.mask,.85,.32)*(m-self.mask)
        v=np.fft.irfft(s*self.mask*self.eq)*WIN
        out=self.tail+v[:N]
        self.tail=v[N:]
        self.rms=float(np.sqrt(np.maximum(0,spec[BAND]-self.noise[BAND]).sum())/N)
        if self.first:
            self.first=False
            return b''
        rms=out.std()
        # Keep room noise from becoming as loud as speech between words.
        # Undo a one-frame transient only after the following frame confirms it.
        if self.before_spike is not None and rms<self.peak_ref/10:
            self.peak_ref=self.before_spike
            self.recovery=6
            self.after_spike=self.before_spike
        elif self.recovery==5 and rms<self.peak_ref/5:
            # Filter ringing from the impulse can spill into the next window.
            self.peak_ref=self.after_spike
        # Key contact can ring across several frames before the ready cue.
        # Only release the gain hold once two consecutive frames confirm
        # a large level drop. Never gate or trim the opening waveform.
        frame=self.total//(N*2)-1
        if frame<=7:
            self.opening_peak=max(self.opening_peak,rms)
        if frame<=18 and self.opening_peak>250 and self.peak_ref>250:
            if rms<self.opening_peak/8:
                self.opening_quiet+=1
                if self.opening_quiet==2:
                    self.peak_ref=rms
                    self.opening_peak=0.
                    self.opening_quiet=0
                    # A key strike is not a stationary room noise estimate.
                    # Reset its residual energy to the calibrated baseline.
                    if self.opening_noise is not None:
                        self.track=spec.copy()
                        self.noise=self.opening_noise.copy()
                    self.before_spike=None
                    self.after_spike=self.peak_ref
                    self.recovery=6
            else:self.opening_quiet=0
        self.before_spike=self.peak_ref if rms>max(1500.,self.peak_ref*12) else None
        self.peak_ref=max(self.peak_ref*.956,rms)
        floor=np.sqrt((self.noise*self.eq**2).sum())/N
        target=min(178.,3100/max(self.peak_ref,1.),2050/max(1.,floor))
        old=self.gain or target
        peak=max(abs(out).max(),1.)
        rise=.42 if self.recovery else .10
        self.recovery=max(0,self.recovery-1)
        self.gain=min(30200/peak,old+(target-old)*(.90 if target<old else rise))
        out*=np.linspace(min(old,32000/peak),self.gain,N)
        a=np.abs(out)
        return snd.pcm(np.where(a<23500,out,np.sign(out)*(23500+7000*np.tanh((a-23500)/7000))))
    def flush(self):
        return self.process(np.zeros((N,2)))

def render(samples,style,lag,power):
    p=ArrayProcessor(style,lag,power)
    blocks=[p.process(x) for x in samples[:len(samples)//N*N].reshape(-1,N,2)]
    return b''.join(blocks)+p.flush()

async def stream(device,stop):
    proc=await asyncio.create_subprocess_exec(str(snd.ROOT/'desk-input'),device,stdout=asyncio.subprocess.PIPE,stdin=asyncio.subprocess.DEVNULL,stderr=asyncio.subprocess.DEVNULL)
    try:
        timeout=0
        while not stop():
            try:chunk=await asyncio.wait_for(proc.stdout.readexactly(4*N),.06)
            except asyncio.TimeoutError:
                timeout+=1
                if timeout>=35:raise snd.MicError('内置麦克风未能响应，请检查系统声音设置。')
                continue
            except asyncio.IncompleteReadError:
                if stop():break
                raise snd.MicError('内置麦克风已断开。')
            timeout=0
            yield np.frombuffer(chunk,'<i2').astype(float).reshape(-1,2)
    finally:
        if proc.returncode is None:
            try:proc.terminate()
            except ProcessLookupError:pass
        await proc.communicate()

async def record(device,stopped,sink,status):
    from contextlib import aclosing
    dsp=ArrayProcessor(*profile())
    startup=[]
    valid=0
    ready=False
    level=0.
    frames=0
    async with aclosing(stream(device,stopped)) as it:
        async for frame in it:
            frames+=1
            if not ready:
                if usable(frame):startup.append(frame)
                else:startup.clear()
                if len(startup)<3:
                    if frames>=100:raise snd.MicError('内置麦克风没有返回有效音频，请检查静音状态。')
                    continue
                # Preserve the frames that triggered readiness. Suppress DC startup clicks.
                ready=True
                dsp.wake_frames=frames-len(startup)
                # Initialize each high-pass section to the first sample's
                # steady state instead of treating the ADC bias as an impulse.
                dsp.state[:]=sosfilt_zi(snd.HPF)[:,:,None]*startup[0][0][None,None,:]
                if dsp.baseline:
                    dsp.baseline.state[:]=sosfilt_zi(snd.HPF)*startup[0][0].mean()
                block=startup
            else:block=[frame]
            for x in block:
                buf=dsp.process(x)
                if buf:sink(buf)
                valid+=1
                # Already sending speech while the visual cue waits for a stable input.
                if valid==8:status('ready',0.)
                level=max(level*.82,dsp.rms)
            if frames%5==0:status('level',level)
    if ready:
        buf=dsp.flush()
        if buf:sink(buf)
    return dsp
