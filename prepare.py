"""Build a private staging tree. Nothing here starts a microphone or a desktop service."""
import hashlib, json, platform, shutil, subprocess, sys, tarfile, urllib.request, zipfile
from pathlib import Path
ROOT=Path(__file__).resolve().parent
FILES={n:h for h,n in (line.split() for line in (ROOT/'assets.sha256').read_text().splitlines())}
MODEL='https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2025-09-09.tar.bz2'
ARCHIVE='7305f7905bfcf77fa0b39388a313f3da35c68d971661a65475b56fb2162c8e63'
def valid(path,digest):
    if not path.is_file():return False
    with path.open('rb') as f:return hashlib.file_digest(f,'sha256').hexdigest()==digest
def fetch(url,path,digest):
    if valid(path,digest):return
    print('下载并校验',path.name,flush=True)
    temp=path.with_suffix('.part')
    with urllib.request.urlopen(url,timeout=100) as r,temp.open('wb') as f:shutil.copyfileobj(r,f)
    if not valid(temp,digest):raise ValueError('SHA256 校验失败 '+path.name)
    temp.replace(path)
def assets(cache):
    cache.mkdir(parents=True,exist_ok=True)
    files={}
    for name,digest in FILES.items():
        local=ROOT/'resources'/name
        if local.exists():
            if not valid(local,digest):raise ValueError('本地文件校验失败 '+name)
            files[name]=local
            continue
        p=cache/name
        if not valid(p,digest):
            if name.endswith('.whl'):
                pkg='sherpa-onnx-core' if '_core-' in name else 'sherpa-onnx'
                with urllib.request.urlopen(f'https://pypi.org/pypi/{pkg}/2.0.4/json',timeout=30) as resp:
                    url=next(it['url'] for it in json.load(resp)['urls'] if it['filename']==name)
                fetch(url,p,digest)
            else:
                arc=cache/'sense.tar.bz2'
                fetch(MODEL,arc,ARCHIVE)
                with tarfile.open(arc) as tf:
                    for info in tf:
                        leaf=Path(info.name).name
                        if leaf in ('model.int8.onnx','tokens.txt') and info.isfile():
                            with (cache/leaf).open('wb') as f:shutil.copyfileobj(tf.extractfile(info),f)
        if not valid(p,digest):raise ValueError('资源校验失败 '+name)
        files[name]=p
    return files

def prepare(dest):
    if platform.machine()!='x86_64' or sys.version_info[:2]!=(3,12):
        sys.exit('需要 Ubuntu 24.04 x86_64 的系统 Python 3.12')
    files=assets(Path.home()/'.cache/rime-voice-install')
    for sub in ('adaptive','hold','speaker'):
        shutil.copytree(ROOT/'src'/sub,dest/('rime-voice-'+sub),ignore=shutil.ignore_patterns('__pycache__'))
    audio=dest/'rime-voice-adaptive'
    lib=dest/'rime-voice-speaker/lib'
    for name,path in files.items():
        if name.endswith('.whl'):
            with zipfile.ZipFile(path) as z:z.extractall(lib)
        else:shutil.copyfile(path,audio/name)
    for name in ('input','desk-input'):
        subprocess.run(['cc','-O2',name+'.c','-o',name,'-lpulse-simple','-lpulse'],cwd=audio,check=True)
    subprocess.run([sys.executable,'-c','import second_pass; second_pass.recognizer(); print("本机识别模型加载成功")'],cwd=audio,check=True)
    # ZIP extraction does not always preserve executable bits.
    base=dest/'package'
    shutil.copytree(ROOT/'base',base,ignore=shutil.ignore_patterns('__pycache__'))
    for f in (base,*base.rglob('*')):
        f.chmod(0o755 if f.is_dir() or f.name in ('postinst','postrm','rime-voice') else 0o644)
    subprocess.run(['dpkg-deb' ,'--root-owner-group','--build',str(base),str(dest/'rime-voice-ibus.deb')],check=True)
if __name__=='__main__':prepare(Path(sys.argv[1]).resolve())
