"""FireRedASR2-AED with fixed 16 kHz features and a bounded per-utterance KV cache."""
from pathlib import Path
import numpy as np


def candidates(scores, tokens, winner, count=3):
    """Decoder posterior on its own prefix. Never treat this as a Qwen score."""
    scores = np.asarray(scores, dtype=np.float32)
    values = np.exp(scores - scores[winner])
    denominator = float(values.sum())
    if not np.isfinite(denominator) or denominator <= 0:
        return ()
    top = np.argpartition(-values, min(count, len(scores)-1))[:count]
    return tuple((tokens.get(int(k), ''), round(float(values[k])/denominator, 5))
                 for k in sorted(top, key=values.__getitem__, reverse=True)
                 if k == winner or values[k] >= .008 * denominator)


class FireRed:
    device = 'CPU'

    def __init__(self, model_dir: Path, threads=8):
        import kaldi_native_fbank as knf
        import onnxruntime as ort
        self.fbank = knf.OnlineFbank
        self.options = opt = knf.FbankOptions()
        opt.frame_opts.dither = 0.
        opt.frame_opts.snip_edges = True
        opt.mel_opts.num_bins = 80
        opt.mel_opts.high_freq = 0.

        def session(name, workers):
            opts = ort.SessionOptions()
            opts.intra_op_num_threads = workers
            opts.inter_op_num_threads = 1
            opts.add_session_config_entry('session.intra_op.spin_duration_us', '500')
            return ort.InferenceSession(str(model_dir/(name+'.int8.onnx')),
                                        sess_options=opts, providers=['CPUExecutionProvider'])

        self.encoder = session('encoder',threads)
        self.decoder = session('decoder',min(6,threads))
        meta = self.encoder.get_modelmeta().custom_metadata_map
        if meta['model_type'] != 'fire-red-asr-aed' or int(meta['feat_dim']) != 80:
            raise ValueError('Unexpected FireRed model')
        self.mean = np.fromstring(meta['cmvn_mean'],sep=',',dtype=np.float32)
        self.scale = np.fromstring(meta['cmvn_inv_stddev'],sep=',',dtype=np.float32)
        self.layers = int(meta['num_decoder_layers'])
        self.heads = int(meta['num_head'])
        self.width = int(meta['head_dim'])
        self.max_len = int(meta['max_len'])
        self.sos, self.eos = int(meta['sos']), int(meta['eos'])
        lines = (model_dir/'tokens.txt').read_text(encoding='utf-8').splitlines()
        self.tokens = {int(i): w.replace('▁',' ') for w,i in (line.rsplit(' ',1) for line in lines)}

    def transcribe(self, samples):
        self.evidence = []
        self.truncated = False
        if len(samples) < 1600 or not np.any(samples):
            return ''
        bank = self.fbank(self.options)
        bank.accept_waveform(16000,(samples*32768).tolist())
        bank.input_finished()
        n = bank.num_frames_ready
        features = np.stack([bank.get_frame(i) for i in range(n)])
        features = (features - self.mean) * self.scale
        ck, cv = self.encoder.run(None, {'x':features[None], 'x_len':np.array([n],np.int64)})
        # Bound cache copies by utterance length. A fresh cache prevents cross-talk.
        # The old 8/s cap cut off fast speech and even a single brief acronym.
        limit = min(max(8, 6 + n*12//100), self.max_len//2)
        capacity = min(n*8//100, self.max_len//2) + 4
        shape = (self.layers,1,capacity,self.heads,self.width)
        ids = np.array([[self.sos]],np.int64)
        offset = np.zeros(1,np.int64)
        feed = {'tokens':ids, 'offset':offset,'n_layer_cross_k':ck, 'n_layer_cross_v':cv,
                'in_n_layer_self_k_cache':np.zeros(shape,np.float32),
                'in_n_layer_self_v_cache':np.zeros(shape,np.float32)}
        parts = []
        for step in range(limit):
            # Preserve the model's calibrated cache shape on ordinary speech.
            # Grow only if decoding would have exhausted the original cache.
            if step>=capacity-2:
                for key in ('in_n_layer_self_k_cache','in_n_layer_self_v_cache'):
                    feed[key] = np.pad(feed[key],((0,0),(0,0),(0,limit+4-capacity),(0,0),(0,0)))
                capacity = limit+4
            offset[0] = step
            logits, feed['in_n_layer_self_k_cache'], feed['in_n_layer_self_v_cache'] = self.decoder.run(None,feed)
            scores = logits[0,0]
            index = int(scores.argmax())
            if index == self.eos:
                break
            ids[0,0] = index
            parts.append(self.tokens[index])
            self.evidence.append(candidates(scores, self.tokens, index))
            # Stop a degenerate loop without removing natural repeated words.
            if step >= max(11, n*8//100) and any(
                    parts[-span:]*5 == parts[-5*span:] for span in (1, 2, 3, 4)):
                self.truncated = True
                break
        else:
            self.truncated = True
        return ''.join(parts).strip()
