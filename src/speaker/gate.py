from pathlib import Path
import sys,os,asyncio,functools,fcntl
B=Path(__file__).resolve().parent
profile=B/'profile.npz'
@functools.lru_cache(maxsize=1)
def model():
    sys.path.insert(0,str(B/'lib'))
    import sherpa_onnx as so
    cfg=so.SpeakerEmbeddingExtractorConfig(model=str(B/'model.onnx'),num_threads=2,debug=False)
    return so.SpeakerEmbeddingExtractor(cfg)
def embed(pcm):
    import numpy as np
    x=np.frombuffer(pcm,dtype='<i2').astype('float32')/32768
    if len(x)<16000 or x.std()<0.001: raise ValueError('声音太短或太轻，请靠近麦克风说完整的一句话。')
    ext=model()
    s=ext.create_stream()
    s.accept_waveform(16000,x)
    s.input_finished()
    if not ext.is_ready(s):raise ValueError('声音不足，请重试。')
    v=np.array(ext.compute(s))
    if not np.isfinite(v).all() or np.linalg.norm(v)<1e-6:raise ValueError('无法提取声纹。')
    return v/np.linalg.norm(v)
def match(pcm):
    import numpy as np
    with np.load(profile,allow_pickle=False) as p:
        refs=p['refs']
        thresholds=p['thresholds']
    def ok(data):
        return bool(np.any(refs@embed(data)>=thresholds))
    if len(pcm)<=128000:return ok(pcm)
    # Reject mixed turns when an entire voiced interval fails verification.
    starts=list(range(0,len(pcm)-96000,64000))+[len(pcm)-96000]
    seen=False
    for i in starts:
        section=pcm[i:i+96000]
        if np.frombuffer(section,'<i2').std()<35:continue
        if not ok(section):return False
        seen=True
    return seen
def install(engine):
    from rime_voice.asr import VoiceSession,SessionError,SessionCancelled
    from rime_voice import asr
    class Verified(VoiceSession):
        async def _file_chunks(self):
            for i in range(0,len(self.pcm),3200):
                if self._cancel.is_set():raise SessionCancelled()
                yield self.pcm[i:i+3200]
                await asyncio.sleep(0)
        async def _run(self):
            with open(B/'record.lock','a') as guard:
                try: fcntl.flock(guard,fcntl.LOCK_SH|fcntl.LOCK_NB)
                except BlockingIOError: raise SessionError('声纹录入中，不用按右 Alt。')
                return await self._verified()
        async def _verified(self):
            if not (B/'enabled').exists():return await super()._run()
            self.pcm=bytearray()
            cap=self._capture=asr.AudioCapture(self.cfg)
            try:
                cap.start(asyncio.get_running_loop())
                if self._stop.is_set():cap.stop()
                async for chunk in self._mic_chunks():
                    self.pcm.extend(chunk)
            finally:
                cap.close()
                self._capture=None
            if self._cancel.is_set():raise SessionCancelled()
            if not self._stop.is_set():raise SessionError('录音中断，请重试。')
            try:passed=match(self.pcm)
            except ValueError as e:raise SessionError(str(e)) from e
            except Exception as e:raise SessionError('本机声纹检查不可用，请打开声纹设置。') from e
            if not passed:raise SessionError('声纹未匹配，本次未发送。请靠近话筒重说。')
            if self._cancel.is_set():raise SessionCancelled()
            self.source='file'
            return await super()._run()
    engine.VoiceSession=Verified
