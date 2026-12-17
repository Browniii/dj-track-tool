"""Wrappers around the analysis tools. Each returns plain Python data.

  beats     Beat This! (CPJKU, ISMIR 2024)          -> beats, downbeats
  sections  All-In-One (mir-aidj, own environment)  -> labelled segments (+ beats)
  key       Essentia KeyExtractor                    -> key per section
  genre     Essentia Discogs-EffNet (400 styles)     -> style scores
  mood      Essentia classification heads            -> mood scores
"""
from __future__ import annotations

import atexit
import json
import multiprocessing
import os
import signal
import subprocess
import threading
from concurrent.futures import ProcessPoolExecutor
from functools import lru_cache
from importlib.util import find_spec
from pathlib import Path

import numpy as np

from . import keys as K
from .util import log, which

# these have to be set before TensorFlow loads: no GPU search, no pages of startup messages
os.environ.setdefault("TF_CPP_MIN_LOG_LEVEL", "3")
os.environ.setdefault("CUDA_VISIBLE_DEVICES", "-1")
os.environ.setdefault("OMP_WAIT_POLICY", "PASSIVE")       # waiting threads sleep instead of spinning

# ----------------------------------------------------------------- beats ---


@lru_cache(maxsize=1)
def _beat_this_model(device: str):
    import torch
    from beat_this.inference import Audio2Beats
    torch.set_num_threads(min(8, len(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else os.cpu_count() or 8))   # more doesn't help it and slows the steps running next to it
    return Audio2Beats(checkpoint_path="final0", device=device, dbn=False)


def beats_beat_this(path: Path, cfg) -> dict:
    # hand over the samples: Beat This!'s own file loader needs TorchCodec with newer PyTorch
    from .analysis import read_mono
    track = _beat_this_model("cpu")                      # on a graphics card it runs in the section finder instead (there: LOUD)
    frames = track.spect2frames(track.signal2spect(read_mono(path) * 1.414, 44100))
    beats, downbeats = track.frames2beats(*frames)
    return {"beats": [float(b) for b in beats], "downbeats": [float(d) for d in downbeats], "frames": [f.float().cpu().tolist() for f in frames]}


def has_beat_this() -> bool:
    try:
        import beat_this.inference  # noqa: F401
        return True
    except Exception:  # noqa: BLE001
        return False


# -------------------------------------------------------------- sections ---

def allin1_exe(cfg) -> str | None:
    return which("allin1", cfg["tools"].get("allin1"))


class SectionFinder:
    """All-In-One and Beat This! in allin1's own Python environment, kept open between tracks (see sections_worker.py).
    Loading its models takes longer than using them on a graphics card."""

    def __init__(self) -> None:
        self._p: subprocess.Popen | None = None
        self._lock = threading.Lock()
        self.device = ""

    def _start(self, cfg) -> None:
        # the launcher script sits next to the Python it belongs to
        python = Path(allin1_exe(cfg)).resolve().parent / "python"
        env = {k: v for k, v in os.environ.items() if k != "CUDA_VISIBLE_DEVICES"}
        self._p = subprocess.Popen(
            [str(python), "-u", str(Path(__file__).with_name("sections_worker.py")), cfg["analysis"].get("device", "auto")],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, encoding="utf-8",
            env=env, start_new_session=True)
        self.device = self._answer()["ready"]
        log.info("  beats and sections run on the %s", "graphics card" if self.device == "cuda" else "processor (slow)")

    def _answer(self) -> dict:
        line = self._p.stdout.readline()
        if not line:
            raise RuntimeError("the section finder stopped unexpectedly")
        d = json.loads(line)
        if "error" in d:
            raise RuntimeError(d["error"])
        return d

    def find(self, wav: Path, cfg, sections: bool, beats: str) -> dict:
        """Labelled segments, beats and downbeats; empty when it isn't installed or fails."""
        if not allin1_exe(cfg):
            return {}
        with self._lock:
            try:
                if self._p is None or self._p.poll() is not None:
                    self._start(cfg)
                self._p.stdin.write(json.dumps({"wav": str(wav), "sections": sections, "beats": beats}) + "\n")
                self._p.stdin.flush()
                return self._answer()
            except (OSError, RuntimeError, ValueError) as e:
                log.warning("Section finder failed: %s", e)
                return {}

    def close(self) -> None:
        """Stop it, also in the middle of a track, and give the graphics card its memory back."""
        p, self._p = self._p, None
        if p and p.poll() is None:
            try:
                os.killpg(p.pid, signal.SIGKILL)         # it has helper processes of its own
            except (AttributeError, OSError):
                p.kill()
            p.wait()


sections = SectionFinder()
atexit.register(sections.close)


# ------------------------------------------------------------------- key ---

def has_essentia() -> bool:
    return find_spec("essentia") is not None             # importing it here would keep 1 GB for as long as the app is open


class Listener:
    """Essentia and its models in a process of their own: kept between songs, gone (with their memory) after the last one."""

    def __init__(self) -> None:
        self._pool: ProcessPoolExecutor | None = None
        self._lock = threading.Lock()

    def submit(self, fn, *args):
        with self._lock:
            if self._pool is None or self._pool._broken:         # a crashed helper is started again for the next song
                self._pool = ProcessPoolExecutor(1, mp_context=multiprocessing.get_context("spawn"), initializer=_quiet)
            return self._pool.submit(fn, *args)

    def close(self) -> None:
        with self._lock:
            pool, self._pool = self._pool, None
        if pool:
            workers = list((pool._processes or {}).values())
            pool.shutdown(wait=False, cancel_futures=True)
            for p in workers:
                p.kill()


def _quiet() -> None:
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    import essentia
    essentia.log.infoActive = False


listener = Listener()
atexit.register(listener.close)


def keys_of(wav: Path, spans: list[tuple[float, float]], profile: str) -> list[tuple[str, float]]:
    """Key of the whole song, then of every span (seconds)."""
    audio = load_mono(wav, 44100)
    return [key_of(audio, profile), *(key_of(audio[int(a * 44100):int(b * 44100)], profile) for a, b in spans)]


def load_mono(path: Path, sr: int):
    import essentia.standard as es
    # the file of an analysis is at half volume (see probe.py); the genre models need it as loud as it was
    return es.MonoLoader(filename=str(path), sampleRate=sr, resampleQuality=4)() * 2


def key_of(audio: np.ndarray, profile: str, sr: int = 44100) -> tuple[str, float]:
    import essentia.standard as es
    if len(audio) < sr * 4:
        return "", 0.0
    key, scale, strength = es.KeyExtractor(profileType=profile, sampleRate=sr)(audio)
    return K.normalize(key, scale), float(strength)


# --------------------------------------------------------- genre / mood ---

ESSENTIA_MODELS = "https://essentia.upf.edu/models"
EFFNET = "discogs-effnet-bs64-1"
MOOD_HEADS = ["mood_happy", "mood_sad", "mood_relaxed", "mood_aggressive", "mood_party",
              "danceability", "mtg_jamendo_moodtheme"]


def model_files(cfg) -> dict[str, tuple[str, list[str]]]:
    """name -> (local dir, [urls]) for every model `djtool models` downloads."""
    files = {EFFNET: [f"{ESSENTIA_MODELS}/feature-extractors/discogs-effnet/{EFFNET}.pb",
                      f"{ESSENTIA_MODELS}/feature-extractors/discogs-effnet/{EFFNET}.json"]}
    for h in MOOD_HEADS:
        base = f"{ESSENTIA_MODELS}/classification-heads/{h}/{h}-discogs-effnet-1"
        files[f"{h}-discogs-effnet-1"] = [base + ".pb", base + ".json"]
    return files


def models_dir(cfg) -> Path:
    d = cfg.library / "models"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _meta(model: Path) -> dict:
    return json.loads(model.with_suffix(".json").read_text(encoding="utf-8"))


def _output(meta: dict, purpose: str) -> str | None:
    for o in meta.get("schema", {}).get("outputs", []):
        if o.get("output_purpose") == purpose:
            return o["name"]
    return None


def ml_tags(path: Path, cfg) -> tuple[dict, dict]:
    """Returns (style scores, mood scores). Empty dicts if models are missing."""
    import essentia.standard as es
    mdir = models_dir(cfg)
    effnet = mdir / f"{EFFNET}.pb"
    if not effnet.exists():
        log.warning("Genre/mood models not downloaded yet - run: djtool models")
        return {}, {}
    audio = load_mono(path, 16000)
    meta = _meta(effnet)
    styles: dict[str, float] = {}
    if cfg["analysis"].get("genre_ml", True):
        act = es.TensorflowPredictEffnetDiscogs(graphFilename=str(effnet),
                                                output=_output(meta, "predictions") or "PartitionedCall:0")(audio)
        mean = np.asarray(act).mean(axis=0)
        styles = {c: float(s) for c, s in zip(meta["classes"], mean)}
    moods: dict[str, float] = {}
    if cfg["analysis"].get("mood_ml", True):
        emb = es.TensorflowPredictEffnetDiscogs(graphFilename=str(effnet),
                                                output=_output(meta, "embeddings") or "PartitionedCall:1")(audio)
        for h in MOOD_HEADS:
            pb = mdir / f"{h}-discogs-effnet-1.pb"
            if not pb.exists():
                continue
            hm = _meta(pb)
            inp = hm.get("schema", {}).get("inputs", [{}])[0].get("name", "model/Placeholder")
            out = _output(hm, "predictions") or "model/Softmax"
            pred = np.asarray(es.TensorflowPredict2D(graphFilename=str(pb), input=inp, output=out)(emb)).mean(axis=0)
            classes = hm.get("classes", [])
            if h == "mtg_jamendo_moodtheme":
                for c, s in zip(classes, pred):
                    moods[c] = max(moods.get(c, 0.0), float(s))
            else:
                # binary heads: ["happy", "non_happy"] - keep the positive class
                for c, s in zip(classes, pred):
                    if not c.startswith("non") and not c.startswith("not"):
                        moods[c] = float(s)
    return styles, moods
