#!/usr/bin/python3
"""Install and restore per-user files. Keep the previous tree until uninstall."""
import argparse,json,os,re,shutil,subprocess
from pathlib import Path
from datetime import datetime
ROOT=Path(__file__).resolve().parent
HOME=Path.home()
STATE=HOME/'.local/state/rime-voice-whisper'
SYS=ROOT/'system'
NAMES=['rime-voice-final.service','rime-voice-hold.service']
def detect():
    info=json.loads(subprocess.check_output(['pw-dump'],timeout=4))
    devices={n['id']:n.get('info',{}).get('params',{}) for n in info}
    candidates=[]
    for n in info:
        props=n.get('info',{}).get('props',{})
        name=props.get('node.name','')
        if props.get('media.class')!='Audio/Source' or not re.fullmatch(r'alsa_input\.pci-[a-zA-Z0-9_.:-]+',name):continue
        routes=devices.get(props.get('device.id'),{})
        if any(r.get('name')=='analog-input-internal-mic' for r in routes.get('EnumRoute',[])):
            candidates.append(name)
    if len(candidates)!=1:raise SystemExit('无法唯一确定内置模拟麦克风，安装已停止。请检查 PipeWire 的输入配置。')
    return candidates[0]
def present(p):return p.exists() or p.is_symlink()
def deploy(stage,node,awake):
    if present(STATE):raise SystemExit('已安装或上次安装未完成，请先运行 bash uninstall.sh。')
    audio=stage/'rime-voice-adaptive'
    source=audio/'soundpath.py'
    source.write_text(source.read_text().replace('alsa_input.pci-0000_04_00.6.analog-stereo',node))
    files={HOME/'.local/share'/src.name:src for src in stage.glob('rime-voice-*') if src.is_dir()}
    for name in NAMES:files[HOME/'.config/systemd/user'/name]=SYS/name
    menu=HOME/'.local/share/applications/rime-voice-adaptive.desktop'
    item=stage/'settings.desktop'
    panel=str(HOME/'.local/share/rime-voice-adaptive/panel.py')
    if any(c in panel for c in ('"',chr(92),'$',chr(96),'%',chr(10))):raise SystemExit('主目录包含桌面快捷方式不支持的符号')
    item.write_text((SYS/'settings.desktop').read_text().replace('@PANEL@',panel))
    files[menu]=item
    if awake:
        opt=stage/'61-rime-internal-awake.lua'
        opt.write_text((SYS/opt.name).read_text().replace('@NODE@',node))
        files[HOME/'.config/wireplumber/main.lua.d'/opt.name]=opt
    STATE.mkdir(parents=True,mode=0o700)
    (STATE/'saved').mkdir()
    manifest=[]
    (STATE/'files').write_text('[]')
    for dst,src in files.items():
        dst.parent.mkdir(parents=True,exist_ok=True)
        if present(dst):shutil.move(dst,STATE/'saved'/dst.name)
        manifest.append(str(dst.relative_to(HOME)))
        (STATE/'files').write_text(json.dumps(manifest))
        if src.is_dir():shutil.copytree(src,dst)
        else:shutil.copyfile(src,dst)
    (HOME/'.config/rime-voice').mkdir(mode=0o700,parents=True,exist_ok=True)
def restore():
    if not (STATE/'files').exists():raise SystemExit('没有本安装程序的记录。')
    store=STATE.with_name('rime-voice-removed-'+datetime.now().strftime('%Y%m%d-%H%M%S'))
    store.mkdir(mode=0o700)
    for rel in reversed(json.loads((STATE/'files').read_text())):
        dst=HOME/rel
        if present(dst):shutil.move(dst,store/dst.name)
        old=STATE/'saved'/dst.name
        if present(old):shutil.move(old,dst)
    STATE.rename(store/'history')
    print('本次安装文件已移至',store)
if __name__=='__main__':
    os.umask(0o077)
    parser=argparse.ArgumentParser()
    parser.add_argument('action',choices=['detect','deploy','restore'])
    parser.add_argument('--stage',type=Path)
    parser.add_argument('--awake',action='store_true')
    args=parser.parse_args()
    if args.action=='detect':print(detect())
    if args.action=='deploy':deploy(args.stage,detect(),args.awake)
    if args.action=='restore':restore()
