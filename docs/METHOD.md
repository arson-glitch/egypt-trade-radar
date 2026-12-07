# Method

> Phase 0 draft. Only the rules that are already settled are written down. Metric definitions
> (growth, shares, unit values, HHI, mirror gap, data quality, opportunity score) are completed
> in Phase 2, and each one gets a formula, a worked example and its caveats.

## Ground rules

1. **No number is invented.** Missing data stays `null` and is shown as "missing" in tables and
   reports. Nothing is interpolated, carried forward or filled with zero.
2. **Every number traces back** to a cached official response (source, query, release date) and a
   metric defined in this document.
3. **Unreliable is labelled.** Estimated weights, missing quantities, revised data and HS breaks
   are flagged next to the number they affect.

## HS revisions

Egypt reported its imports in **HS2012 for 2014-2021** and **HS2022 from 2022**. It never used
HS2017. Every series for 2015 onward therefore crosses one revision, between 2021 and 2022.

Rules, using the UNSD HS2022→HS2012 correlation table:

| Relationship of a watchlist code | Treatment |
|---|---|
| 1:1 (same content in both versions) | Join the series. No flag. |
| n:1 where the other HS2022 targets are only the new headings 8524 (display modules) or 8549 (e-waste) | Join the series and mark it "minor technical break 2021/2022". |
| Code split in HS2022 (e.g. 150910 → 150920/30/40) | Never join at 6 digits. Use the 4-digit heading, which is continuous, or show two separate series with a break. |
| Anything else | Not joined. The series is shown with a break, and the code is flagged in the report. |

The relationship for each watchlist code is listed in [WATCHLIST_REVIEW.md](WATCHLIST_REVIEW.md).

## Units

- Comtrade values are USD. Egypt's imports are valued CIF and partners' exports FOB.
- Weights are net kg. Supplementary quantities are used only where the unit is stated and
  convertible.
- Eurostat values are EUR and quantities are in 100 kg. Conversion rules are set in Phase 4.
