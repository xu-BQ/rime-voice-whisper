"""Local recovery only. Reads filtered audio from stdin and writes one transcript."""
import sys,re
from pathlib import Path
import numpy as np
ROOT=Path(__file__).resolve().parent
sys.path.insert(0,str(ROOT.parent/'rime-voice-speaker/lib'))
import sherpa_onnx as so

def recognizer():
    return so.OfflineRecognizer.from_sense_voice(model=str(ROOT/'model.int8.onnx'),
        tokens=str(ROOT/'tokens.txt'),num_threads=3,language='auto',use_itn=False)
def chunks(x):
    pos=0
    while len(x)-pos>25*16000:
        segment=x[pos+16*16000:pos+24*16000].reshape(-1,1600)
        i=pos+16*16000+int(np.argmin(segment.std(axis=1)))*1600+800
        yield x[pos:i]
        pos=i
    yield x[pos:]
def one(rec,x):
    s=rec.create_stream()
    s.accept_waveform(16000,np.pad(x,(4800,4000)))
    rec.decode_stream(s)
    return s.result
def transcribe(rec,data):
    x=np.frombuffer(data,'<i2').astype('float32')/32768
    texts=[]
    for piece in chunks(x):
        if not len(piece) or np.ptp(piece)==0:continue
        r=one(rec,piece)
        text=re.sub(r'<\|[^|]*\|>', '', r.text).strip()
        event=getattr(r,'event','').strip('<|>').lower()
        if event and event!='speech': continue
        if not any(c.isalnum() for c in text):continue
        # Keep full English clauses. Reject implausible rates and long runs
        # of isolated letters instead of dropping every four-word sentence.
        latin=re.findall(r"[A-Za-z]+",text)
        letters=sum(map(len,latin))
        if letters>len(piece)*24/16000+12:continue
        if len(latin)>=6 and sum(len(w)==1 for w in latin)*3>len(latin)*2:continue
        if sum(c.isalnum() for c in text)==1 and len(piece)>32000:continue
        if re.search(r'(.{1,8})\1{4,}',text):continue
        if text.strip(" 。！？,.!?，") in {'嗯','啊','呃','哦','噢','唉','哎','哈','字幕','谢谢观看','感谢观看','谢谢大家','谢谢大家的观看'}:continue
        if len(re.findall(r'[\u4e00-\u9fff]',text))>len(piece)*10/16000+4:continue
        if texts and re.search(r'[A-Za-z0-9]$',texts[-1]) and re.match(r'[A-Za-z0-9]',text):
            texts.append(' ')
        texts.append(text)
    return ''.join(texts)
if __name__=='__main__':
    data=sys.stdin.buffer.read()
    if data:
        rec=recognizer()
        text=transcribe(rec,data)
        if not text and "--cleaned" not in sys.argv:
            from quiet_retry import recover
            clean=recover(data)
            if clean:text=transcribe(rec,clean)
        print(text)
