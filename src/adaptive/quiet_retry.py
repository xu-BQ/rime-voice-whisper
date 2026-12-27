"""One additional local pass for a faint utterance masked by steady background noise."""
import numpy as np
from scipy.signal import stft,istft
from scipy.ndimage import gaussian_filter

def recover(data):
    x=np.frombuffer(data,'<i2').astype(float)
    if len(x)<2400 or len(x)>30*16000:return b''
    _,_,z=stft(x,16000,nperseg=512,noverlap=352)
    power=abs(z)**2
    floor=np.percentile(power[:,1:-1],20,axis=1,keepdims=True)*4.48
    # Require several changing, above-floor frequency bands over time.
    bands=power[8:168].reshape(20,8,-1).sum(1)
    noise=floor[8:168].reshape(20,8).sum(1)[:,None]
    active=(bands>4*(noise+0.5)).sum(0)>=3
    if np.count_nonzero(active)<9 or np.count_nonzero(active[1:]&active[:-1])<5:return b''
    mask=gaussian_filter(np.clip(1-1.3*floor/(power+1e-8),.09,1),(.85,1.2))
    _,y=istft(z*mask,16000,nperseg=512,noverlap=352)
    # Activity is a retry criterion, not a crop boundary. Retain soft words.
    y=y[:len(x)]
    y*=min(6,30000/max(np.max(abs(y)),1))
    return np.rint(y).astype('<i2').tobytes()
