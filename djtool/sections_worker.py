"""All-In-One and Beat This! as a helper that stays open, so models load once instead of once per track.

Runs inside allin1's own Python environment, not djtool's (see backends.SectionFinder):
    <allin1 python> sections_worker.py <auto|cuda|cpu>
One JSON request per line on stdin {"wav": path, "sections": bool, "beats": "beat_this" or "allin1"},
one JSON answer per line on stdout {"segments", "beats", "downbeats", "frames", "beats_by"}.
"""
import functools
import json
import os
import sys

os.environ.setdefault("HF_HUB_DISABLE_XET", "1")          # that download method can hang forever in WSL

os.environ.setdefault("OMP_WAIT_POLICY", "PASSIVE")       # waiting threads sleep instead of spinning

import numpy as np  # noqa: E402
import torch  # noqa: E402

LOUD = 1.414                                              # the tracker hears more at this volume; tempo_search was tuned with it
STEMS = ["bass", "drums", "other", "vocals"]              # the order the model was trained with


# ---- neighborhood attention in plain PyTorch -------------------------------------------------
# The same maths as NATTEN, whose graphics card version would need the CUDA compiler to build.

@functools.lru_cache(maxsize=256)
def _windows(length: int, kernel: int, dilation: int, device: str):
    """For every position: which positions it looks at, and which relative offsets those are."""
    half, i = kernel // 2, torch.arange(length)
    step, pos = i % dilation, i // dilation
    total = (length + dilation - 1) // dilation
    total = total - (step >= dilation - (total * dilation - length)).long()
    past_end = pos + half >= total
    start = (pos - half).clamp(min=0) + past_end * (total - pos - half - 1)
    offset = half + (pos < half) * (half - pos) + past_end * (total - pos - 1 - half)
    k = torch.arange(kernel)
    return (((start[:, None] + k) * dilation + step[:, None]).to(device), (offset[:, None] + k).to(device))


def qk_1d(q, k, bias, kernel, dilation):
    look, offset = _windows(q.shape[2], kernel, dilation, str(q.device))
    score = torch.einsum("bhld,bhlkd->bhlk", q, k[:, :, look])
    return score if bias is None else score + bias[:, offset]


def av_1d(a, v, kernel, dilation):
    look, _ = _windows(v.shape[2], kernel, dilation, str(v.device))
    return torch.einsum("bhlk,bhlkd->bhld", a, v[:, :, look])


def _look_2d(x, kernel, dilation):
    (ly, oy), (lx, ox) = (_windows(n, kernel, dilation, str(x.device)) for n in x.shape[2:4])
    near = x[:, :, ly[:, None, :, None], lx[None, :, None, :]]                    # b h y x ky kx d
    return near.flatten(4, 5), oy, ox


def qk_2d(q, k, bias, kernel, dilation):
    near, oy, ox = _look_2d(k, kernel, dilation)
    score = torch.einsum("bhyxd,bhyxkd->bhyxk", q, near)
    return score if bias is None else score + bias[:, oy[:, None, :, None], ox[None, :, None, :]].flatten(3, 4)


def av_2d(a, v, kernel, dilation):
    near, _, _ = _look_2d(v, kernel, dilation)
    return torch.einsum("bhyxk,bhyxkd->bhyxd", a, near)


# ---- the steps of allin1.analyze, without files in between -----------------------------------

_frames = None


def _spectrogram(pcm: np.ndarray) -> np.ndarray:
    """The settings of allin1/spectrogram.py."""
    global _frames
    from madmom.audio.signal import FramedSignalProcessor, Signal
    if _frames is None:
        from madmom.audio.spectrogram import FilteredSpectrogramProcessor, LogarithmicSpectrogramProcessor
        from madmom.audio.stft import ShortTimeFourierTransformProcessor
        from madmom.processors import SequentialProcessor
        _frames = SequentialProcessor([
            FramedSignalProcessor(frame_size=2048, fps=100), ShortTimeFourierTransformProcessor(),
            FilteredSpectrogramProcessor(num_bands=12, fmin=30, fmax=17000, norm_filters=True),
            LogarithmicSpectrogramProcessor(mul=1, add=1)])
    return np.asarray(_frames(Signal(pcm, sample_rate=44100, num_channels=1)))


def _card_works() -> bool:
    """is_available() alone also says yes to cards that are too new or too old for this PyTorch."""
    try:
        return torch.cuda.is_available() and bool(torch.ones(8, 8, device="cuda").mm(torch.ones(8, 8, device="cuda")).sum() > 0)
    except Exception:  # noqa: BLE001
        return False


class Finder:
    def __init__(self, device: str):
        from multiprocessing import Pool
        self.pool = Pool(4)                               # before the graphics card is touched
        self.device = "cuda" if device != "cpu" and _card_works() else "cpu"
        if self.device == "cuda":
            torch.set_num_threads(2)                      # the processor is needed by the other steps
            from allin1.models import dinat
            dinat.natten1dqkrpb, dinat.natten1dav, dinat.natten2dqkrpb, dinat.natten2dav = qk_1d, av_1d, qk_2d, av_2d
        self.split = self.model = self.tracker = None     # loaded when first needed

    def move(self, device: str) -> None:
        self.device, self.split, self.model, self.tracker = device, None, None, None
        torch.cuda.empty_cache()

    @staticmethod
    def read(wav: str) -> np.ndarray:
        import wave
        with wave.open(wav, "rb") as w:
            if w.getframerate() != 44100 or w.getsampwidth() != 2:
                raise ValueError("needs a 44.1 kHz 16-bit WAV")
            x = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).reshape(-1, w.getnchannels())
        return x.astype(np.float32).T / 16384.0           # channels, samples; the file is at half volume (see probe.py)

    def stems(self, x: np.ndarray) -> list:
        """What `demucs.separate` does: normalize, split, undo, 16 bit."""
        from demucs.apply import apply_model
        if self.split is None:
            from demucs.pretrained import get_model
            self.split = get_model("htdemucs").to(self.device).eval()
        x = torch.from_numpy(x)
        x = x.expand(2, -1) if x.shape[0] == 1 else x[:2]
        ref = x.mean(0)
        mean, std = ref.mean(), ref.std() + 1e-8
        out = apply_model(self.split, ((x - mean) / std)[None], device=self.device, shifts=1, split=True, overlap=0.25)[0]
        out = out.cpu() * std + mean
        by_name = dict(zip(self.split.sources, out))
        pcm = []
        for name in STEMS:
            s = by_name[name]
            s = s / max(1.01 * s.abs().max().item(), 1)
            pcm.append((s.clamp(-1, 1) * 32767).round().short().T.contiguous().numpy())
        return pcm

    def beats(self, x: np.ndarray) -> dict:
        try:
            from beat_this.inference import Audio2Beats
        except ImportError:                               # set up before this helper did beats: djtool does them itself
            return {}
        if self.tracker is None:
            self.tracker = Audio2Beats(checkpoint_path="final0", device=self.device, dbn=False)
        t = self.tracker
        frames = t.spect2frames(t.signal2spect(x.mean(0) * LOUD, 44100))   # how sure it is, 50 times a second
        beats, downbeats = t.frames2beats(*frames)
        return {"beats": [float(b) for b in beats], "downbeats": [float(b) for b in downbeats], "beats_by": "beat_this",
                "frames": [[round(v, 2) for v in f.float().cpu().tolist()] for f in frames]}

    @torch.no_grad()
    def find(self, wav: str, sections: bool, beats: str) -> dict:
        x = self.read(wav)
        out = self.beats(x) if beats == "beat_this" else {}
        if not sections and beats != "allin1":
            return out
        from allin1.postprocessing import postprocess_functional_structure, postprocess_metrical_structure
        if self.model is None:
            from allin1.models import load_pretrained_model
            self.model = load_pretrained_model("harmonix-all", device=self.device)
        spec = np.stack(self.pool.map(_spectrogram, self.stems(x)))
        logits = self.model(torch.from_numpy(spec).unsqueeze(0).to(self.device))
        out["segments"] = [{"start": float(s.start), "end": float(s.end), "label": s.label}
                           for s in postprocess_functional_structure(logits, self.model.cfg)]
        if beats == "allin1":
            m = postprocess_metrical_structure(logits, self.model.cfg)
            out.update(beats=[float(b) for b in m["beats"]], downbeats=[float(b) for b in m["downbeats"]], beats_by="allin1")
        return out


def main() -> None:
    answers = os.fdopen(os.dup(1), "w", encoding="utf-8")
    os.dup2(2, 1)                                         # whatever the libraries print stays out of the answers

    def say(d):
        answers.write(json.dumps(d) + "\n")
        answers.flush()
    try:
        finder = Finder(sys.argv[1] if len(sys.argv) > 1 else "auto")
    except Exception as e:  # noqa: BLE001
        say({"error": f"{type(e).__name__}: {e}"})
        raise SystemExit(1) from None
    say({"ready": finder.device})
    for line in sys.stdin:
        try:
            d = json.loads(line)
            want = d["wav"], bool(d.get("sections")), d.get("beats", "")
            try:
                answer = finder.find(*want)
            except torch.cuda.OutOfMemoryError:           # a game is using the card: do this one on the processor
                finder.move("cpu")
                answer = finder.find(*want)
                finder.move("cuda")
            say(answer)
        except Exception as e:  # noqa: BLE001
            say({"error": f"{type(e).__name__}: {e}"})
        if finder.device == "cuda":
            torch.cuda.empty_cache()                      # leave the memory to games and DJ software between tracks


if __name__ == "__main__":
    main()
