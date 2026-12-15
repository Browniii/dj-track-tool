"""Wrappers around the analysis tools. Each returns plain Python data.

  beats     Beat This! (CPJKU, ISMIR 2024)          -> beats, downbeats
  sections  All-In-One (mir-aidj, allin1 CLI)       -> labelled segments (+ beats)
  key       Essentia KeyExtractor                    -> key per section
  genre     Essentia Discogs-EffNet (400 styles)     -> style scores
  mood      Essentia classification heads            -> mood scores
"""
from __future__ import annotations

import json
import shutil
import tempfile
from functools import lru_cache
from pathlib import Path

import numpy as np

from . import keys as K
from .util import log, run, which

# ----------------------------------------------------------------- beats ---


@lru_cache(maxsize=1)
def _beat_this_model(device: str):
    from beat_this.inference import File2Beats
    return File2Beats(checkpoint_path="final0", device=device, dbn=False)


def beats_beat_this(path: Path, cfg) -> tuple[list[float], list[float]]:
    f2b = _beat_this_model(cfg["analysis"].get("device", "cpu"))
    beats, downbeats = f2b(str(path))
    return [float(b) for b in beats], [float(d) for d in downbeats]


def has_beat_this() -> bool:
    try:
        import beat_this.inference  # noqa: F401
        return True
    except Exception:  # noqa: BLE001
        return False


# -------------------------------------------------------------- sections ---

def allin1_exe(cfg) -> str | None:
    return which("allin1", cfg["tools"].get("allin1"))


def run_allin1(path: Path, cfg, wav: Path | None = None) -> dict | None:
    """Run the allin1 CLI (installed in its own environment) and read its JSON."""
    exe = allin1_exe(cfg)
    if not exe:
        return None
    work = Path(tempfile.mkdtemp(prefix="allin1-"))
    try:
        src = wav or path
        run([exe, str(src), "-o", str(work / "out"), "--demix-dir", str(work / "demix"),
             "--spec-dir", str(work / "spec"), "-d", cfg["analysis"].get("device", "cpu")],
            timeout=1800, cwd=work)
        js = next((work / "out").glob("*.json"), None)
        return json.loads(js.read_text(encoding="utf-8")) if js else None
    except Exception as e:  # noqa: BLE001
        log.warning("allin1 failed: %s", e)
        return None
    finally:
        shutil.rmtree(work, ignore_errors=True)


# ------------------------------------------------------------------- key ---

def has_essentia() -> bool:
    try:
        import essentia.standard  # noqa: F401
        return True
    except Exception:  # noqa: BLE001
        return False


def load_mono(path: Path, sr: int):
    import essentia.standard as es
    return es.MonoLoader(filename=str(path), sampleRate=sr, resampleQuality=4)()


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
