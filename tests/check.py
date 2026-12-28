"""No root, no real microphone, no cloud request or changes to installed files."""
import os,sys,subprocess,tempfile,zipfile,json,shutil
from pathlib import Path
root=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(root))
import manage,prepare
with tempfile.TemporaryDirectory(prefix='voice test ') as d:
    home=Path(d)/'测试用户'
    stage=Path(d)/'stage'
    manage.HOME=home
    manage.STATE=home/'.local/state/rime-voice-whisper'
    prepare.prepare(stage)
    dest=home/'.local/share/rime-voice-adaptive'
    dest.mkdir(parents=True)
    (dest/'old').write_text('restore')
    subprocess.run(['dpkg-deb','-x',stage/'rime-voice-ibus.deb',stage/'extract'],check=True)
    manage.deploy(stage,'alsa_input.pci-test.analog-stereo',True)
    assert not (dest/'old').exists()
    assert os.access(dest/'desk-input',os.X_OK)
    env=dict(os.environ,HOME=str(home),PYTHONPATH=str(stage/'extract/usr/lib/rime-voice')+':'+str(home/'.local/share/rime-voice-speaker'))
    subprocess.run([sys.executable,'-c',"""
import speech,desk,soundpath,asyncio,numpy as np,second_pass
from rime_voice.config import Config
assert soundpath.HP=='alsa_input.pci-test.analog-stereo'
request=speech.payload(Config(),[],internal=True)['request']
assert request['force_to_speech_time']==2600 and request['end_window_size']==800
assert not request['enable_ddc'] and not request['enable_accelerate_text']
text='还有还有，我是说三点，不对，四点。'
assert speech.correct(text,speech.settings())==text
assert len(desk.render(np.zeros((16000,2)),*desk.profile()))==32000
assert second_pass.recognizer()
from types import SimpleNamespace
from unittest.mock import patch
import json
request=speech.payload(Config(),speech.GENERIC,internal=True)
assert {"word":"muse"} in json.loads(request["request"]["corpus"]["context"])["hotwords"]
assert speech.correct("缪斯女神",speech.DEFAULT)=="缪斯女神"
with patch.object(second_pass,"one") as decode:
    assert not second_pass.transcribe(None,bytes(64000))
    decode.assert_not_called()
    for phrase in ("OPEN THE FILE AND RUN THE TEST","请打开 Visual Studio Code and run the tests"):
        decode.return_value=SimpleNamespace(event="Speech",text=phrase)
        assert second_pass.transcribe(None,bytes(95998)+bytes([1,0]))==phrase
    decode.return_value=SimpleNamespace(event="Noise",text="OPEN THE FILE")
    assert not second_pass.transcribe(None,bytes(95998)+bytes([1,0]))
print('设备适配、参数、原文、双声道音频和本机模型检查通过')
"""],cwd=dest,env=env,check=True)
    manage.restore()
    assert (dest/'old').read_text()=='restore'
    assert not (home/'.config/systemd/user/rime-voice-final.service').exists()
    print('隔离安装和旧版恢复通过')
