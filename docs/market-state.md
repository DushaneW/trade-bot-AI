# Market state

Before any entry rule runs, Quorum measures what kind of process the price is following right now. The code is
`quorum/state.py`; this page is its specification. Setting: crypto, closed one-minute candles, holding periods from
minutes to hours, history window of 760 bars.

## 1. The vector

With log returns r_t = ln(C_t / C_{t-1}):

| # | Variable | Estimator | Reads as |
| --- | --- | --- | --- |
| 1 | `vol` | ln(σ_t / median σ), with σ²_t = λσ²_{t-1} + (1-λ)r²_t, λ = 0.94 | how violent the market is against its own normal |
| 2 | `memory` | Lo-MacKinlay z of VR(q) = Var(r^(q)) / (q Var(r)), q = 8, n = 240 | > 0 persistent (trend), < 0 anti-persistent (mean reversion); H ≈ 0.5 + ln VR / (2 ln q) |
| 3 | `drift` | slope / sd(slope) from a local-linear-trend Kalman filter on ln C, measurement noise σ²_t | a drift the noise does not explain |
| 4 | `tails` | ln((J + 0.5) / (n·p + 0.5)), J = count of \|r_t\| > 4σ_{t-1} over n = 240, p = 6.33e-5 | jumps against what a Gaussian would produce |
| 5 | `impact` | ln(EWMA₃₀(\|r\| / dollar volume) / median) | how far price moves per unit traded (Amihud) |

The five are not independent by construction. On the tests' fake exchange, raw `vol` and `impact` correlate at 0.91, because
Amihud contains \|r\|. The vector the rest of the system sees is therefore made orthogonal: each variable is
robust-standardised over the window (median and MAD), mean-centred, and Gram-Schmidt removes from each the part the
earlier ones explain, in the order of the table. After this the largest pairwise correlation is 0.00. On the
fake exchange, `impact` carries little that `vol` does not, because its volume is random; on an exchange it should
carry more.

A sixth number, `shift`, is not part of the vector: the 1-Wasserstein distance between the last 120 standardised
returns and the 640 before them. It answers "has the distribution itself changed?".

## 2. Algorithm

Everything is O(n) in the window, one pass per estimator, about 2 ms for 760 bars:

```
r      = diff(ln close)
sigma  = ewma_sigma(r)                          # RiskMetrics recursion
vol    = ln(sigma / median(sigma))
vr, z  = variance_ratio(r, q=8, n=240)          # rolling sums of r, r^2 and overlapping q-bar returns
drift  = kalman_drift(ln close, sigma)          # 2-state filter, level and slope
tails  = jump_ratio(r, sigma)                   # jumps against sigma before the jump
impact = amihud(r, volume * close)
vector = orthogonalise([vol, z, drift, tails, impact])[last]
shift  = wasserstein(r[-120:] / s, r[:-120] / s)
regime = classify(vol, z, drift, tails, shift)
```

Regimes, checked in this order:

| Regime | Condition | What the risk layer does |
| --- | --- | --- |
| shock | σ above 2.5× its median, or `tails` above ln 20, or `shift` above 0.5 | no new entries |
| trend | `memory` z > 2 and \|`drift`\| t > 2 | normal |
| revert | `memory` z < -2 | normal |
| noise | anything else | normal; the null hypothesis |

The default is noise. A directional regime needs two-sided 95% evidence, on both memory and drift for a trend. A
false trend costs money; a missed one costs an opportunity.

## 3. Calibration

Measured with `tests/test_state.py` and the same processes at 30 to 40 seeds each:

| True process | Classified as |
| --- | --- |
| random walk | noise 39 of 40, revert 1 (the expected 5% false alarm, one side) |
| AR(1) increments with φ = 0.3 plus drift | trend 18 of 40, noise 22, never revert |
| Ornstein-Uhlenbeck, κ = 0.15 | revert 24 of 40, noise 16, never trend |
| volatility ×6 over the last 15 bars | shock 40 of 40 |
| three jumps of 3 to 4% | shock 40 of 40 |

`shift` under the null (Student-t, 3 degrees of freedom, same distribution in both windows): the 95% quantile is
0.21 and the 99% quantile 0.25. The alarm is set at 0.30, shock at 0.50.

## 4. Where the model stops holding

- **Fewer than 300 closed bars.** No state is reported; the market counts as noise.
- **Gaps in the data.** The estimators assume equally spaced bars. A feed outage makes the variance ratio and the
  Kalman slope meaningless; the engine's stale-data check stops trading on that account.
- **Heteroskedasticity.** The variance-ratio z uses the homoskedastic standard error. Volatility clustering inflates
  it, so `memory` fires a little too often in turbulent but directionless markets. Shock detection usually catches
  those first.
- **Regime changes inside the window.** All estimators look back 240 bars. A trend that started 30 bars ago is
  diluted, which is the price of stable estimates.
- **Reflexivity.** If many participants trade the same states, the edge in them decays. The council's scoring and
  the post-mortem's regime check are how Quorum notices.

## 5. First research task

Before writing any entry rule on top of this, check that the regimes carry information on real data:

> On one month of real one-minute BTC/USDT candles, compute the state on every bar and the return over the next 60
> bars. H0: the distribution of forward returns is the same in every regime. Test with a Kruskal-Wallis test
> across the four regimes, and separately whether forward |return| is larger after shock than after noise (one-sided
> Mann-Whitney). Use only every 60th bar so the samples do not overlap. Reject the regime model for entries if
> neither test is significant at 1% after a Bonferroni correction for two tests.

The backtest's analyst records per regime already give a first, weaker look at this; the task above is the
clean version.
