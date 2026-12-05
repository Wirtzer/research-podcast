"""PCM bounds, fades and level matching for the local dialogue renderer."""
import numpy as np

SR = 24000
HEAD, TAIL, FIN, FOUT, TARGET_DB = 0.04, 0.12, 0.010, 0.030, -20.0


def speech_bounds(x, hop=120, db=-55.0):
    n = len(x) // hop
    if n == 0:
        return 0, len(x)
    e = 20 * np.log10(np.sqrt((x[:n * hop].reshape(n, hop) ** 2).mean(1)) + 1e-9)
    idx = np.nonzero(e > db)[0]
    if len(idx) == 0:
        return 0, 0
    return idx[0] * hop, (idx[-1] + 1) * hop


def peak_and_clipping(x):
    """Peak absolute level, and how many samples are at full scale (>= 0.999)."""
    if len(x) == 0:
        return 0.0, 0
    return float(np.abs(x).max()), int((np.abs(x) >= 0.999).sum())


def _active_db(x, db=-45):
    n = len(x) // 240
    e = 20 * np.log10(np.sqrt((x[:n * 240].reshape(n, 240) ** 2).mean(1)) + 1e-9)
    a = e > db
    return 10 * np.log10(np.mean((x[:n * 240].reshape(n, 240)[a] ** 2)) + 1e-12)


def trim_gain(x):
    """Trim around speech, fade edges and apply a single gain."""
    a, b = speech_bounds(x)
    a = max(0, a - int(HEAD * SR))
    b = min(len(x), b + int(TAIL * SR))
    y = x[a:b].copy()
    y[:int(FIN * SR)] *= np.linspace(0, 1, int(FIN * SR))
    y[-int(FOUT * SR):] *= np.linspace(1, 0, int(FOUT * SR))
    g = 10 ** ((TARGET_DB - _active_db(y)) / 20)
    pk = np.abs(y).max() * g
    if pk > 0.89:
        g *= 0.89 / pk
    return (y * g).astype(np.float32), {"head_trim_s": a / SR, "tail_trim_s": (len(x) - b) / SR,
                                        "gain_db": float(20 * np.log10(g)), "peak_after": float(np.abs(y * g).max())}


def to_pcm16(x):
    return (np.clip(x, -1, 1) * 32767).round().astype(np.int16)
