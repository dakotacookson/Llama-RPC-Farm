"""3D embedding projection for the memory visualizer.

PCA via SVD for modest sizes (good structure), random projection for very
large inputs (fast). Output is normalised to roughly [-1, 1] per axis.
"""
try:
    import numpy as np
except Exception:  # numpy is optional; degrade gracefully
    np = None


def _random_projection(x):
    d = x.shape[1]
    rng = np.random.default_rng(42)
    r = rng.standard_normal((d, 3)).astype(np.float32)
    return x @ r


def _fallback(vectors):
    out = []
    for v in vectors:
        v = list(v) + [0.0, 0.0, 0.0]
        out.append([float(v[0]), float(v[1]), float(v[2])])
    m = max((abs(c) for row in out for c in row), default=0.0) or 1.0
    return [[c / m for c in row] for row in out]


def project(vectors):
    if np is None:
        return _fallback(vectors), "first3"
    x = np.asarray(vectors, dtype=np.float32)
    if x.ndim != 2 or x.shape[0] == 0 or x.shape[1] < 3:
        return [], "none"
    n, d = x.shape
    x = x - x.mean(axis=0, keepdims=True)
    if n <= 8000:
        method = "pca"
        try:
            u, s, _ = np.linalg.svd(x, full_matrices=False)
            y = u[:, :3] * s[:3]
        except Exception:
            method = "rp"
            y = _random_projection(x)
    else:
        method = "rp"
        y = _random_projection(x)
    m = float(np.max(np.abs(y))) or 1.0
    return (y / m).tolist(), method
