# Sample size (DRAFT 0.1)

Status: draft for the clinical lead and statistician; nothing here is a prediction of device performance. Every input is a planning
assumption chosen by the study team. **The retrospective CinC 2017 and MIT-BIH figures are not inputs** and are not copied as
expected performance for the AD8232 chain (they come from other hardware, other lead positions and a different population).
Tables between `GENERATED` markers are written by `python scripts/validation/sample_size.py --write-doc docs/validation/sample-size.md`
and checked by `tests/test_validation_protocol.py`; do not edit them by hand.

## 1. Method

Endpoints P1 (sensitivity when classified) and P2 (specificity when classified) are binomial proportions, estimated in two
different groups of people (reference AF; reference non-AF). Intervals are exact (Clopper-Pearson): for x successes in n, the
lower limit L solves P(X >= x | n, L) = alpha and the upper limit U solves P(X <= x | n, U) = alpha, with alpha = 0.025 for a
two-sided 95% interval. The program computes these through the regularised incomplete beta function (standard library only) and
is checked against `scipy.stats.beta.ppf` in the tests.

**Lower-bound design (used for the pre-registered targets).** Let L0 be the target and p1 the assumed true proportion, p1 > L0.
The exact lower bound exceeds L0 exactly when the number of successes X is at least k*, where k* is the smallest k with
P(X >= k | n, L0) <= 0.025. The power is P(X >= k* | n, p1). We take the smallest n with power at least 0.90, additionally
requiring that every n' in [n, n+50] also reaches 0.90, because exact power is a saw-tooth in n. Each endpoint is powered at
0.90; the two use different participants, so the probability that both succeed if the assumptions hold is 0.90 x 0.90 = 0.81.

**Normal-approximation cross-check (hand arithmetic, not used for the result).**
n = ((z_{0.975} sqrt(L0 (1-L0)) + z_{0.90} sqrt(p1 (1-p1))) / (p1 - L0))^2 with z_{0.975} = 1.95996 and z_{0.90} = 1.28155.
- Sensitivity, p1 = 0.90, L0 = 0.80: ((1.95996 x 0.4 + 1.28155 x 0.3) / 0.10)^2 = (1.16845 / 0.10)^2 = 136.5.
- Specificity, p1 = 0.95, L0 = 0.90: ((1.95996 x 0.3 + 1.28155 x 0.21794) / 0.05)^2 = (0.86730 / 0.05)^2 = 300.9.
The exact figures below are larger (149 and 316) because the exact interval is wider than the normal one and the count is discrete.

**Precision design (the 5, 7.5 and 10 point half-width table).** Smallest n at which the exact 95% interval at the expected count
x = floor(n p + 0.5) has half-width (U - L) / 2 at most d, with the same stability rule over the next 25 values of n.

## 2. Base case

Assumed sensitivity 0.90 (target lower bound 0.80) and specificity 0.95 (target 0.90) are placeholders for the clinical lead to
replace **[FILL]**. The classified fractions (0.60 among AF, 0.85 among non-AF) and the 5% loss are deliberately cautious planning
numbers with no measurement behind them; the blinded internal pilot (protocol section 8) replaces them.

<!-- BEGIN GENERATED sample-size:headline -->
| Quantity | Sensitivity (AF reference) | Specificity (non-AF reference) |
|---|---|---|
| Assumed true value p1 (planning assumption) | 0.90 | 0.95 |
| Pre-registered lower-bound target L0 | 0.80 | 0.90 |
| One-sided alpha (exact, = two-sided 95% interval) | 0.025 | 0.025 |
| Required power per endpoint | 0.90 | 0.90 |
| Participants with a classified result needed, n | 149 | 316 |
| Critical successes k* (smallest k with P(X>=k \| n, L0) <= alpha) | 129 | 295 |
| P(X>=k* \| n, L0), must be <= 0.025 | 0.0244 | 0.0243 |
| Exact power P(X>=k* \| n, p1) at n | 0.9318 | 0.9243 |
| Exact power at n-1 (shows n is the smallest; stricter stability rule also applied) | 0.8978 | 0.8874 |
| Assumed classified fraction (planning assumption) | 0.60 | 0.85 |
| Assumed loss (reference unusable, withdrawn) | 0.05 | 0.05 |
| Participants to enrol = ceil(n / (classified fraction x (1 - loss))) | 262 | 392 |

Total to enrol: 262 + 392 = **654**. Joint power for both co-primary endpoints = 0.90 x 0.90 = 0.81 (different participants, so the two events are independent).
<!-- END GENERATED sample-size:headline -->

## 3. Precision table

<!-- BEGIN GENERATED sample-size:precision -->
| Assumed value | Half-width 5 points | 7.5 points | 10 points |
|---|---|---|---|
| Sensitivity 0.90 | 159 | 77 | 42 |
| Sensitivity 0.95 | 97 | 52 | 33 |
| Specificity 0.95 | 97 | 52 | 33 |
| Specificity 0.97 | 68 | 35 | 26 |

Cells are the number of participants with a classified result in that reference group (AF for sensitivity, non-AF for specificity) at which the exact 95% interval, at the expected count, has half-width (upper - lower)/2 at most the column value.
<!-- END GENERATED sample-size:precision -->

## 4. How the answer moves with the assumptions

<!-- BEGIN GENERATED sample-size:sensitivity -->
| Endpoint | Assumed true value | Target L0 | n classified | Enrol at planned classified fraction |
|---|---|---|---|---|
| Sensitivity | 0.88 | 0.80 | 237 | 416 |
| Sensitivity | 0.90 | 0.80 | 149 | 262 |
| Sensitivity | 0.92 | 0.80 | 101 | 178 |
| Sensitivity | 0.95 | 0.80 | 55 | 97 |
| Specificity | 0.93 | 0.90 | 964 | 1194 |
| Specificity | 0.95 | 0.90 | 316 | 392 |
| Specificity | 0.97 | 0.90 | 141 | 175 |

Effect of the classified fraction on the AF enrolment (sensitivity n fixed at the base case):

| Classified fraction among AF | 0.50 | 0.60 | 0.70 | 0.80 |
|---|---|---|---|---|
| AF participants to enrol | 314 | 262 | 225 | 197 |
<!-- END GENERATED sample-size:sensitivity -->

If the true specificity is 0.93 rather than 0.95 the requirement is roughly three times larger; if the classified fraction among AF
is 0.50 rather than 0.60 the AF enrolment rises by about 20%. Neither assumption is known.

## 5. Recruitment

<!-- BEGIN GENERATED sample-size:recruitment -->
| Assumed AF prevalence among eligible people approached (assumption) | People to approach to fill the AF quota |
|---|---|
| 0.05 | 5240 |
| 0.10 | 2620 |
| 0.20 | 1310 |

If both quotas are filled the AF share of the enrolled sample is 262 / 654 = 0.401. This is set by the design (AF participants recruited against a quota, for example from an arrhythmia clinic or ECG laboratory; non-AF participants enrolled until their quota is filled), not by population prevalence.
<!-- END GENERATED sample-size:recruitment -->

The prevalences are placeholders to be replaced by a site audit of the referral mix before quotas are fixed. They are not
measured and not claims about India.

## 6. What this calculation does not cover

Subgroups (age, sex, skin tone, motion, site) are not powered; their cells will be small and are shown as counts with exact
intervals. No calculation is made for all-attempt sensitivity or specificity, which depend on the classified fractions and are
reported whatever they turn out to be. Clustering is absent (one site, one strip per participant). Recomputing with other inputs:
`python scripts/validation/sample_size.py --json` prints the headline numbers; the constants are at the top of the script.
