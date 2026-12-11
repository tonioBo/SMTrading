"""The Deflated Sharpe Ratio (Bailey & López de Prado, «The Deflated Sharpe Ratio», 2014).

The probability that a strategy's true Sharpe ratio is above the best one expected by luck alone among `n_prove`
independent tries whose Sharpe ratios have variance `varianza`:

    SR0 = sqrt(V) * ((1 - γ) Z⁻¹(1 - 1/N) + γ Z⁻¹(1 - 1/(N e)))          (γ: Euler–Mascheroni)
    DSR = Φ((SR - SR0) sqrt(T - 1) / sqrt(1 - γ3 SR + (γ4 - 1)/4 SR²))

Every Sharpe ratio here is per period (daily: the engine's annualised one divided by √252), γ3 the skewness and γ4 the
kurtosis (not excess: 3 for a normal) of the returns, T their number. With one try SR0 is 0 (the probabilistic Sharpe
ratio against zero). Pure, floats."""

import math
from statistics import NormalDist

EULER = 0.5772156649015329
PERIODI_ANNO = 252
_N = NormalDist()


def giornaliero(sr_annuo: float) -> float:
    return sr_annuo / math.sqrt(PERIODI_ANNO)


def varianza(n: int, somma: float, somma2: float) -> float:
    """Sample variance from the count, the sum and the sum of squares (0 under two values)."""
    if n < 2:
        return 0.0
    return max((somma2 - somma * somma / n) / (n - 1), 0.0)


def sharpe_atteso_massimo(n_prove: int, varianza: float) -> float:
    if n_prove <= 1 or varianza <= 0:
        return 0.0
    a = _N.inv_cdf(1 - 1 / n_prove)
    b = _N.inv_cdf(1 - 1 / (n_prove * math.e))
    return math.sqrt(varianza) * ((1 - EULER) * a + EULER * b)


def deflated_sharpe(sr: float, n_prove: int, varianza: float, t: int, asimmetria: float,
                    curtosi: float) -> float:
    if t < 2:
        return 0.0
    sr0 = sharpe_atteso_massimo(n_prove, varianza)
    den = 1 - asimmetria * sr + (curtosi - 1) / 4 * sr * sr
    den = max(den, 1e-9)
    return _N.cdf((sr - sr0) * math.sqrt(t - 1) / math.sqrt(den))


def momenti(rendimenti: list[float]) -> tuple[float, float]:
    """(skewness, kurtosis) of the returns, population moments; (0, 3) when not computable."""
    n = len(rendimenti)
    if n < 2:
        return 0.0, 3.0
    m = sum(rendimenti) / n
    m2 = sum((r - m) ** 2 for r in rendimenti) / n
    if m2 <= 0:
        return 0.0, 3.0
    m3 = sum((r - m) ** 3 for r in rendimenti) / n
    m4 = sum((r - m) ** 4 for r in rendimenti) / n
    return m3 / m2 ** 1.5, m4 / (m2 * m2)


__all__ = ["deflated_sharpe", "giornaliero", "momenti", "sharpe_atteso_massimo", "varianza"]
