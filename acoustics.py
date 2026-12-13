"""Conservative, sample-aligned second ASR view. Only the approved speech is used.

No playback or system-loopback stream. Repeated-path cancellation handles
a stable delayed copy of the voice, not arbitrary independent speakers.
"""
import numpy as np

RATE = 16000
HOP = 256
WINDOW = np.sqrt(np.hanning(513)[:-1]).astype('f')


def _echo(x):
    # Pitch makes ordinary waveform correlation ambiguous. Inspect the
    # pre-emphasized, partially whitened spectrum for a sharp delayed copy.
    if len(x)<7200:
        return x
    v = np.diff(x,prepend=x[0])
    size = 1 << (2*len(v)-1).bit_length()
    power = np.abs(np.fft.rfft(v,n=size))**2
    corr = np.fft.irfft(power**.65,n=size)[:min(6000,len(x)//3)]
    corr /= max(1.e-12,corr[0])
    delay = 480 + int(np.argmax(np.abs(corr[480:])))
    if abs(corr[delay])<.075:
        return x
    # Require stable polarity across time. Broad natural vowel harmonics
    # or a single transient are not enough to enable cancellation.
    near = corr[max(0,delay-40):delay+41]
    if abs(corr[delay]) < 3.5*np.median(abs(near))+.018:
        return x
    a,b = v[:-delay],v[delay:]
    span = len(a)//5
    left,right = (z[:5*span].reshape(5,span) for z in (a,b))
    energy = np.sum(left**2,1)
    cross = np.sum(left*right,1)
    local = cross/np.sqrt(1.e-18+energy*np.sum(right**2,1))
    if np.count_nonzero(np.sign(corr[delay])*local>.10)<3:
        return x
    g = float(cross.sum() / (energy.sum()+1.e-12))
    if abs(g)<.135 or abs(g)>.60:
        return x
    gain = float(np.clip(g*(1.+g*g),-.54,.54))
    # Truncate the inverse filter rather than recursively feeding a tail
    # into a rejected speaker interval.
    y = x.copy()
    for m in range(1,5):
        cut = m*delay
        if cut>=len(x):
            break
        y[cut:] += (-gain)**m*x[:-cut]
    if np.mean(y*y)>.992*np.mean(x*x):
        return x
    y[x==0] = 0
    return y


def _noise(power):
    # Refresh the profile every 384 ms using a wider neighborhood. The
    # local floor may rise in a new room, but not to that of a held vowel.
    base = np.percentile(power,14,axis=0)
    if len(power)<48:
        return base[None,:]
    bands = []
    for i in range(0,len(power),24):
        local = np.percentile(power[max(0,i-24):i+48],15,axis=0)
        bands.append(np.minimum(local,8*base+1.e-12))
    centers = np.asarray(bands)
    t = np.maximum(0.,(np.arange(len(power))-11.5)/24)
    i = t.astype(int)
    a = (t-i)[:,None]
    return centers[i]*(1-a)+centers[np.minimum(i+1,len(centers)-1)]*a


def enhance(samples, *, strong=False):
    """Adaptive noise, wind/rub and late-tail reduction on one approved segment."""
    x = np.asarray(samples,'f')
    if len(x)<3072 or not np.isfinite(x).all() or np.max(abs(x))<.00004:
        return samples
    x = _echo(x)
    pad = np.pad(x,(HOP,HOP+(-len(x))%HOP))
    frames = np.lib.stride_tricks.sliding_window_view(pad,512)[::HOP]
    spectrum = np.fft.rfft(frames*WINDOW)
    power = abs(spectrum)**2
    total = np.sum(power,1)+1.e-12
    rms = np.sqrt(total)
    floor,typical,high = np.percentile(rms,[12,55,90])
    if high<.001:
        return x
    # Estimate contamination per band. Do not gate unvoiced consonants or
    # turn a short, clean word into noise simply because it has no pauses.
    base = _noise(power)
    low = power[:,:4].sum(1)/total
    wind = (low>.58) & (rms>max(high*.20,typical*.80))
    if wind.sum()<max(5,len(power)*.018) and not np.any(wind & (low>.88) & (rms>high)):
        wind[:] = False
    flat = np.exp(np.mean(np.log(power[:,7:182]+1.e-12),1)) / (np.mean(power[:,7:182],1)+1.e-12)
    previous = np.r_[rms[0],rms[:-1]]
    following = np.r_[rms[1:],rms[-1]]
    # A brief broadband impact should be reduced, not blanked. Require a
    # large excursion above both the local and segment speech level.
    rub = (rms>2.2*high) & (rms>1.4*np.minimum(previous,following)) & ((flat>.12)|(low>.38))
    noise_ratio = float(floor/high)
    strength = float(np.clip((noise_ratio-.038)/.26,0,1)) if len(power)>=26 else 0.
    stationary = float(np.median(np.sum(base,1)) / (high**2+1.e-12))
    if stationary<.00038 or np.median(flat)<.002 and noise_ratio<.09:
        strength = 0.
    if strong:
        strength = min(1.,max(strength,.35))
    # Delayed band power provides a conservative estimate of late energy
    # after a loud vowel. Do not attenuate rising onsets.
    tail = np.zeros_like(power)
    for lag,weight in ((4,.025),(6,.018),(9,.012),(13,.008)):
        tail[lag:] += weight*power[:-lag]
    falling = ((previous>=rms*.96) & (rms<.47*high) & (rms>.025*high))
    diffuse = falling & (tail.sum(1)>.30*total)
    reverb = len(power)>50 and np.mean(diffuse)>.085 and .012<noise_ratio<.18
    if not strength and not wind.any() and not rub.any() and not reverb:
        return x
    mask = np.ones_like(power)
    if strength:
        subtraction = (2.9 if strong else 2.1)*strength*base
        mask *= np.sqrt(np.clip(1.-subtraction/(power+1.e-12),.18 if strong else .32,1.))
    if reverb:
        late = tail[diffuse]/(tail[diffuse]+power[diffuse]+1.e-12)
        mask[diffuse] *= (1.-.26*late)
    if wind.any():
        mask[wind,:6] *= np.array([.07,.12,.34,.60,.82,.96])
    if rub.any():
        mask[rub] *= np.maximum(.40,1.65*high/rms[rub])[:,None]
    mask[1:-1] = .20*mask[:-2]+.60*mask[1:-1]+.20*mask[2:]
    blocks = np.fft.irfft(spectrum*mask,n=512).astype("f")*WINDOW
    y = (blocks[:-1,HOP:]+blocks[1:,:HOP]).ravel()[:len(x)]
    # A masked timeline stays masked, even around a long echo or filter edge.
    y[x==0] = 0
    if not np.isfinite(y).all() or np.mean(y*y)<.08*np.mean(x*x):
        return x
    return np.clip(y,-.995,.995)


def noisy(dry):
    """Persistent interference, not one loud word, a breath or a short click."""
    n = len(dry)//512
    if n<32:
        return False
    frames = dry[:n*512].reshape(n,512)
    levels = np.mean(frames*frames,1)
    floor,peak = np.percentile(levels,[14,90])
    if peak<1.e-9 or floor<.035*peak:
        return False
    p = abs(np.fft.rfft(frames*WINDOW))**2
    return bool(np.sum(np.percentile(p,15,axis=0))>.003*np.percentile(p.sum(1),90))


def second_view(dry):
    # Use the proven stationary fan filter for sustained low-band noise.
    # Other rooms get the time-varying estimator. Never cascade two denoisers.
    from frontend import low_noise, spectral
    if low_noise(dry):
        y = spectral(_echo(dry))
        y[dry==0] = 0
        return y
    return enhance(dry)
