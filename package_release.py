"""Build source and full archives from tracked files and pinned ASR resources."""
import hashlib, shutil, subprocess, zipfile
from pathlib import Path
from prepare import FILES, assets
root='rime-voice-whisper-'+Path('VERSION').read_text().strip()
tracked=[Path(f.decode()) for f in subprocess.check_output(['git','ls-files','-z']).split(b'\0') if f]
paths=assets(Path.home()/'.cache/rime-voice-install')
out=Path('dist')
out.mkdir(exist_ok=True)
sums=[]
def record(path):
    with path.open('rb') as f:
        sums.append(hashlib.file_digest(f,'sha256').hexdigest()+'  '+path.name)
for kind in ('source','full'):
    dest=out/(root+'-'+kind+'.zip')
    files={str(f):f for f in tracked}
    if kind=='full':
        files.update({'resources/'+name:paths[name] for name in FILES})
    with zipfile.ZipFile(dest,'w',compression=zipfile.ZIP_DEFLATED,compresslevel=2) as z:
        for name,f in files.items():
            meta=zipfile.ZipInfo(root+'/'+name, (2026,1,1,0,0,0))
            meta.external_attr=(0o100755 if f.stat().st_mode & 0o111 else 0o100644)<<16
            meta.compress_type=zipfile.ZIP_DEFLATED
            meta._compresslevel=2
            with f.open('rb') as source,z.open(meta,'w') as target:shutil.copyfileobj(source,target)
    with zipfile.ZipFile(dest) as z:
        assert z.testzip() is None
        assert len(z.namelist())==len(files)
    record(dest)
guide=out/'Guide-zh-CN.md'
shutil.copyfile('使用教程.md',guide)
record(guide)
(out/'SHA256SUMS').write_text('\n'.join(sums)+'\n')
