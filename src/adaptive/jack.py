"""Check the actual input mixer on HP 103c:8df9 before calling a route external."""
import re, subprocess, time, json
from pathlib import Path

EXTERNAL = "3.5 毫米独立麦克风"
INTERNAL = "内置麦克风"
UNKNOWN = "模拟输入待确认"

def codec_path(text):
    if 'Subsystem Id: 0x103c8df9' not in text or 'Codec: Realtek ALC236' not in text:
        return None
    try:
        adc=text.split('Node 0x08 [Audio Input]',1)[1].split('Node ',1)[0]
        mixer=text.split('Node 0x23 [Audio Mixer]',1)[1].split('Node ',1)[0]
        if '0x23' not in adc: return None
        pins=mixer.split('Connection: 6',1)[1].split()
        amps=re.findall(r'\[(0x[0-9a-f]+) (0x[0-9a-f]+)\]',mixer)
        if len(amps)!=len(pins):return None
        live=[pin for pin,pair in zip(pins,amps) if any(int(a,16)&128==0 for a in pair)]
        if live==['0x19']:return EXTERNAL
        if live==['0x12']:return INTERNAL
        return UNKNOWN
    except (IndexError, ValueError): return None

def actual(card):
    try:
        if not str(card).isdigit():return None
        return codec_path(Path(f'/proc/asound/card{card}/codec#0').read_text())
    except OSError:return None

def inspect(dev,card):
    params=dev.get("params",{})
    current=next((r for r in params.get('Route',[]) if r.get('direction')=='Input'), {})
    ext=next((r for r in params.get('EnumRoute',[]) if r.get('name')=='analog-input-mic'),{})
    headphones=any(r.get('name')=='analog-output-headphones' and r.get('available')=='yes'
                   for r in params.get('EnumRoute',[]))
    sensed=ext.get('available')=='yes'
    path=actual(card)
    selected=current.get('name')==ext.get('name') and sensed
    if path==EXTERNAL and sensed:label=EXTERNAL
    elif path==INTERNAL:label=INTERNAL
    elif not path and selected:label=EXTERNAL
    elif not path and current.get('name')=='analog-input-internal-mic':label=INTERNAL
    else:label=UNKNOWN
    return dict(label=label,detected=sensed,headphones=headphones,ext=ext,current=current)

def select(dev_id,report,enable=False):
    # Only select an available port. Never reroute an absent jack, change
    # mixer internals or unmute a microphone automatically.
    ext=report['ext']
    if not report['detected'] or not ext.get('devices'):return False
    if report['current'].get('name')==ext['name'] and not enable:return False
    data=dict(index=ext['index'],device=ext['devices'][0],save=bool(enable))
    if enable:
        data["props"]=dict(mute=False,channelVolumes=[.25**3,.25**3])
    subprocess.run(['pw-cli','set-param',str(dev_id),'Route',json.dumps(data)],
                   check=True,timeout=1,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
    time.sleep(.12)
    return True

def hp_card():
    for f in Path('/sys/class/sound').glob('hwC*D0/subsystem_id'):
        try:
            if f.read_text().strip()=='0x103c8df9':
                return int(f.parent.name[3:-2])
        except (ValueError,OSError):
            pass
    return None

def plugged(card):
    if card is None:return False
    try:
        state=subprocess.check_output(['/usr/bin/amixer','-c',str(card),'cget','iface=CARD,name=Mic Jack'],
                                     text=True,timeout=.25,stderr=subprocess.DEVNULL)
        return state.strip().endswith(': values=on')
    except (OSError,subprocess.SubprocessError):
        return False
