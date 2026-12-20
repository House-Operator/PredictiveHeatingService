"""Tiny linear algebra helpers (no numpy: the systems here are 2x2 .. 4x4)."""

from __future__ import annotations

from itertools import product


def solve(a: list[list[float]], b: list[float]) -> list[float] | None:
    """Solve a x = b with Gaussian elimination and partial pivoting.

    Returns None when the matrix is (numerically) singular.
    """
    n = len(b)
    m = [row[:] + [b[i]] for i, row in enumerate(a)]
    for col in range(n):
        pivot = max(range(col, n), key=lambda r: abs(m[r][col]))
        if abs(m[pivot][col]) < 1e-12:
            return None
        m[col], m[pivot] = m[pivot], m[col]
        for r in range(col + 1, n):
            f = m[r][col] / m[col][col]
            if f:
                for c in range(col, n + 1):
                    m[r][c] -= f * m[col][c]
    x = [0.0] * n
    for r in range(n - 1, -1, -1):
        s = m[r][n] - sum(m[r][c] * x[c] for c in range(r + 1, n))
        x[r] = s / m[r][r]
    return x


def _objective(theta: list[float], a: list[list[float]], b: list[float]) -> float:
    n = len(theta)
    quad = sum(theta[i] * a[i][j] * theta[j] for i, j in product(range(n), range(n)))
    return quad - 2.0 * sum(theta[i] * b[i] for i in range(n))


def nnls_normal(a: list[list[float]], b: list[float]) -> list[float]:
    """Non-negative solution of the normal equations a x = b.

    Minimises x'Ax - 2b'x subject to x >= 0 by trying every subset of free
    variables (the problem has at most a handful of variables), which is exact
    and needs no iteration.
    """
    n = len(b)
    best: list[float] | None = None
    best_obj = float("inf")
    for mask in range(1 << n):
        idx = [i for i in range(n) if mask >> i & 1]
        theta = [0.0] * n
        if idx:
            sub = [[a[i][j] for j in idx] for i in idx]
            sol = solve(sub, [b[i] for i in idx])
            if sol is None or any(v < -1e-12 for v in sol):
                continue
            for k, i in enumerate(idx):
                theta[i] = max(sol[k], 0.0)
        obj = _objective(theta, a, b)
        if obj < best_obj - 1e-15:
            best, best_obj = theta, obj
    return best if best is not None else [0.0] * n
