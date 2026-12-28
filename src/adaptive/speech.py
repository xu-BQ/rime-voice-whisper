"""Session scoped dictation: one online stream, one optional on-device second opinion."""
import asyncio, fcntl, json, logging, re, sys, time
from pathlib import Path
import numpy as np
import soundpath as audio
import desk
from rime_voice import asr
import gate

LOG=logging.getLogger("rime_voice.adaptive")
SETTINGS=Path.home()/".config/rime-voice/听写设置.json"
GENERIC=["Codex","muse","ChatGPT","Claude Code","Gemini","DeepSeek","GitHub","Python","Ubuntu","Type-C","Rime","API","MCP"]
DEFAULT={"话筒":"internal","热词":GENERIC,"本机纠错":{},"空结果本机复核":True}

def settings():
    try:
        raw=json.loads(SETTINGS.read_text())
        if not isinstance(raw,dict): raise ValueError()
        cfg={**DEFAULT,**raw}
        if not isinstance(cfg["热词"],list) or not isinstance(cfg["本机纠错"],dict): raise ValueError()
        return cfg
    except (ValueError,OSError):
        return dict(DEFAULT)

def payload(cfg,words,*,internal=False):
    req=asr.build_request_payload(cfg)
    req['request']['enable_ddc']=False
    if internal:
        # Includes 200 ms of existing digital silence. This changes only the
        # server's start-of-stream VAD, never the length, audio or transcript.
        req['request'].update(force_to_speech_time=2600, end_window_size=800,
                              enable_accelerate_text=False)
    # Only the visible list of hotwords is sent. No surrounding text or prior turns.
    words=list(dict.fromkeys(w.strip() for w in words if isinstance(w,str) and 0<len(w.strip())<=30))
    if words:
        req["request"]["corpus"]={"context":json.dumps({"hotwords":[{"word":w} for w in words[:32]]},ensure_ascii=False)}
    return req

def correct(text,cfg):
    # Personal substitutions are literal, single-pass and local. No cascading.
    pairs={a:b for a,b in cfg["本机纠错"].items() if isinstance(a,str) and a and isinstance(b,str) and b}
    if pairs:
        pat="|".join(re.escape(w) for w in sorted(pairs,key=len,reverse=True))
        text=re.sub(pat,lambda m:pairs[m[0]],text)
    # Do not rewrite spellings automatically. Only explicit user pairs above apply.
    return text.strip()

def speech_evidence(data):
    # Only used for the local backup, never as a gate on faint online speech.
    x=np.frombuffer(data,dtype='<i2').astype(float)
    n=len(x)//320
    if n<9:return False
    frames=x[:n*320].reshape(n,320)
    energy=frames.std(1)
    base=np.percentile(energy,18)
    strong=energy>max(15,base*1.38)
    if strong.sum()<4 or np.max(energy)<40:return False
    spec=abs(np.fft.rfft(frames[strong]*np.hanning(320),axis=1))[:,4:134]**2
    broad=spec.max(axis=1)<.79*np.maximum(1,spec.sum(axis=1))
    return broad.sum()>=4

async def offline(data,cancelled):
    args=[]
    if not speech_evidence(data):
        args=["--cleaned"]
        from quiet_retry import recover
        data=await asyncio.to_thread(recover,data)
        if not data or not speech_evidence(data):return ""
        if cancelled():raise asr.SessionCancelled()
        LOG.info("local review: weak input after noise reduction")
    p=await asyncio.create_subprocess_exec(sys.executable,str(audio.ROOT/'second_pass.py'),*args,
        stdin=asyncio.subprocess.PIPE,stdout=asyncio.subprocess.PIPE,stderr=asyncio.subprocess.DEVNULL)
    result=asyncio.create_task(p.communicate(data))
    limit=time.monotonic()+min(35,5+len(data)/32000*.22)
    try:
        while not result.done():
            if cancelled():raise asr.SessionCancelled()
            if time.monotonic()>limit:raise TimeoutError()
            await asyncio.wait([result],timeout=.06)
        out,_=result.result()
        if p.returncode:raise RuntimeError("offline model failed")
        return out.decode().strip()
    finally:
        if p.returncode is None:
            try:p.kill()
            except ProcessLookupError:pass
            await p.wait()
        await asyncio.gather(result,return_exceptions=True)

async def cloud(cfg,words,queue,*,internal=False):
    ws=await asr.AsyncWebSocket.connect(cfg.endpoint,asr.build_headers(cfg),timeout=cfg.connect_timeout)
    tasks=[]
    finished=False
    try:
        await ws.send(asr.full_client_request(payload(cfg,words,internal=internal)))
        async def send():
            nonlocal finished
            seq=2
            pending=bytearray()
            while True:
                packet=await queue.get()
                if packet is None:break
                pending.extend(packet)
                while len(pending)>=3200:
                    await ws.send(asr.audio_request(seq,bytes(pending[:3200])))
                    del pending[:3200]
                    seq+=1
            # Flush the overlap-add tail and give the decoder a clean utterance
            # boundary, without opening the microphone beyond key release.
            pending.extend(bytes(3200-len(pending)))
            finished=True
            await ws.send(asr.audio_request(seq,bytes(pending),last=True))
        async def receive():
            definite=""
            while True:
                msg=asr.parse_server_message(await ws.recv())
                text=asr.extract_text(msg.payload)
                result=(msg.payload or {}).get('result')
                if isinstance(result,dict) and result.get('utterances'):
                    turns=result['utterances']
                    if all(isinstance(u,dict) and u.get('definite') for u in turns):
                        definite=text
                if msg.is_last:
                    if not finished:raise asr.SessionError("语音连接提前结束。")
                    return text or definite
        sender=asyncio.create_task(send())
        receiver=asyncio.create_task(receive())
        tasks=[sender,receiver]
        done,_=await asyncio.wait(tasks,return_when=asyncio.FIRST_COMPLETED)
        if receiver in done:return receiver.result()
        sender.result()
        return await asyncio.wait_for(receiver,cfg.final_timeout)
    finally:
        for task in tasks:
            if not task.done():task.cancel()
        await asyncio.gather(*tasks,return_exceptions=True)
        try:await asyncio.wait_for(ws.close(),.45)
        except Exception:pass

class Adaptive(asr.VoiceSession):
    def show(self,phase,level=0.):
        if hasattr(self,'on_status'):
            self.on_status(self,phase,self.label,level)

    def check_cancel(self):
        if self._cancel.is_set():raise asr.SessionCancelled()

    async def _run(self):
        if self.source!='mic':return await super()._run()
        with open(gate.B/'record.lock','a') as lock:
            try:fcntl.flock(lock,fcntl.LOCK_SH|fcntl.LOCK_NB)
            except BlockingIOError:raise asr.SessionError('正在录入声纹，请稍后重试。')
            try:return await self.dictate()
            except audio.MicError as exc:raise asr.SessionError(str(exc)) from exc

    async def dictate(self):
        opts=settings()
        device,self.label=audio.choose(opts["话筒"])
        protected=(gate.B/'enabled').exists()
        self.show('opening')
        self.check_cancel()
        packets=[]
        q=asyncio.Queue()
        internal=self.label==audio.jack.INTERNAL and device==audio.HP
        # Synthetic leading context only. Gate and offline model get unchanged PCM.
        if internal:q.put_nowait(bytes(6400))
        task=None
        def push(buf):
            nonlocal task
            packets.append(buf)
            if not protected:
                if task is None:task=asyncio.create_task(cloud(self.cfg,opts["热词"],q,internal=internal))
                if not task.done():q.put_nowait(buf)
        try:
            if internal:
                dsp=await desk.record(device,self._stop.is_set,push,self.show)
            else:
                dsp=await audio.record(device,self._stop.is_set,push,self.show,external_only=opts["话筒"]=="jack")
            self.check_cancel()
            if not self._stop.is_set():raise asr.SessionError("话筒录音意外中断。")
            if len(packets)<4:
                raise asr.SessionError(f"{self.label}刚唤醒，请等出现“可以说话”再开口。")
            data=b"".join(packets)
            if protected:
                try:passed=await asyncio.to_thread(gate.match,data)
                except ValueError as exc:raise asr.SessionError(str(exc)) from exc
                except Exception as exc:raise asr.SessionError('本机声纹检查失败，未发送。') from exc
                self.check_cancel()
                if not passed:raise asr.SessionError("声纹未匹配，本次未发送。请靠近话筒重说。")
                for b in packets:q.put_nowait(b)
                task=asyncio.create_task(cloud(self.cfg,opts['热词'],q,internal=internal))
            q.put_nowait(None)
            error=None
            text=""
            # A cloud outage must not discard an utterance already captured.
            end=time.monotonic()+min(self.cfg.final_timeout,3.5+len(data)/160000)
            while not task.done():
                self.check_cancel()
                if time.monotonic()>=end:
                    error=TimeoutError()
                    task.cancel()
                    break
                await asyncio.wait([task],timeout=.06)
            if error is None:
                try:text=task.result().strip()
                except Exception as exc:error=exc
            self.check_cancel()
            route="cloud"
            if error is not None:LOG.info("online failure type=%s",type(error).__name__)
            if not any(ch.isalnum() for ch in text):
                text=""
                route="empty"
                if opts["空结果本机复核"]:
                    self.show('local')
                    try:text=await offline(data,self._cancel.is_set)
                    except asr.SessionCancelled:raise
                    except Exception as exc:
                        LOG.warning("local failure type=%s",type(exc).__name__)
                        raise asr.SessionError("本机复核不可用，请打开听写设置自检。") from exc
                    if text:route="local"
            self.check_cancel()
            LOG.info("mic=%s duration=%.2f clipped=%.3f%% route=%s",self.label,
                     len(data)/32000,100*dsp.overloads/max(dsp.total,1),route)
            if not text:
                if error is not None:raise asr.SessionError("在线识别失败，本机也没听清。请检查网络和话筒。")
                if dsp.overloads>.005*dsp.total:raise asr.SessionError("声音过载，请将麦克风向嘴角外侧移一点。")
                raise asr.SessionError(f"{self.label}没听清。请等“可以说话”后再轻声咬字。")
            return correct(text,opts)
        finally:
            if task:
                if not task.done():task.cancel()
                await asyncio.gather(task,return_exceptions=True)
            packets.clear()
