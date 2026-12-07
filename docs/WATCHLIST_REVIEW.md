# Watchlist HS code review

Reviewed on **2026-12-07** against:

- the Comtrade HS reference lists for HS2012 (H4), HS2017 (H5) and HS2022 (H6)
  (`https://comtradeapi.un.org/files/v1/app/reference/H{4,5,6}.json`);
- the official UNSD correlation tables HS2022→HS2012 and HS2017→HS2012
  (<https://unstats.un.org/unsd/classifications/Econ>).

Egypt reported in HS2012 for 2014-2021 and HS2022 from 2022 (see DATA_SOURCES.md), so the
HS2012→HS2022 correlation is the one that matters.

## Verdict

**No code is wrong.** Every code exists in HS2012, HS2017 and HS2022. **Four codes are broader than
the product line they stand for.** Three lines need unit values read per 6-digit code. One
6-digit split (olive oil) and one small technical break (machinery and vehicle parts) cross the
2021/2022 boundary.

| Line | Codes | Verdict | HS2012→HS2022 | Notes and proposal |
|---|---|---|---|---|
| Raw tobacco | 2401 | OK | 1:1 | Includes stemmed, unstemmed and refuse (240110/20/30). Unit values per 6-digit. |
| Water-pipe tobacco (moassel) | 240311 | OK | 1:1 | Code created in HS2012, so it exists for the whole 2015+ window. HS2022's new heading 2404 (heated tobacco and similar) does not touch 240311. |
| Flavourings for moassel/food | 3302 | **Too broad** | 1:1 | 330210 = flavourings for food/drink. 330290 = other industries (tobacco flavours usually fall here). 330290 also holds fragrance mixtures for perfumes, soaps and cosmetics. **Proposal: split into "Food/drink flavourings" (330210) and "Industrial flavourings incl. tobacco" (330290).** |
| Glycerine / glycerol | 1520, 290545 | OK | 1:1 | Crude (1520) and refined (290545) glycerol have very different prices. Unit values are never blended across the two. |
| Cocoa intermediates | 1803, 1804, 1805 | OK | 1:1 | Paste, butter and powder differ a lot in price, so unit values stay per code. |
| Milk powder | 040210, 040221 | OK | 1:1 | 040210 covers skim powder whether sweetened or not. 040229 (sweetened, fat > 1.5%) is missing. **Optional: add 040229.** |
| Instant noodles | 190230 | **Too broad** | 1:1 | 190230 is "pasta, cooked or otherwise prepared", which includes all prepared pasta and not only instant noodles. No finer international code exists. Egypt's national tariff lines might separate them, but Comtrade publishes HS6 only. Read the figures as an upper bound. |
| Olive oil | 1509 | OK at 4 digits | 6-digit **split** | HS2022 split 150910 (virgin) into 150920 (extra virgin), 150930 (virgin) and 150940 (other virgin). The 4-digit total is continuous. 6-digit series must not be joined across 2021/2022. Pomace oil (1510) is excluded. |
| Coffee | 0901 | OK, broad for prices | 1:1 | Green (090111/12) and roasted (090121/22) coffee differ a lot in price. Unit values per 6-digit. |
| Car parts: brakes | 870830 | OK | n:1, negligible | HS2022 moved flat-panel display modules (new 8524) out of parts headings. For brakes the effect is negligible, but it is noted in the series. Covers parts for all vehicles of 8701-8705, trucks and tractors included. |
| Car parts: suspension | 870880 | OK | n:1, negligible | Same as brakes. |
| Car parts: filters | 842123, 842131 | OK | n:1, negligible | 842123 = oil and fuel filters, 842131 = intake air filters. Same HS2022 carve-outs (8524 displays, 8549 e-waste). Cabin air filters fall in 842139, a very broad industrial code, and are left out on purpose. |
| Car parts: water pumps | 841330 | **Too broad** | n:1, negligible | 841330 covers fuel, oil **and** coolant pumps for piston engines. HS6 cannot isolate water pumps, and neither can EU CN8 (84133020 = injection pumps, 84133080 = "fuel, lubricating or cooling medium pumps" excluding injection pumps). Comtrade has no supplementary quantity unit for it, but net weight exists. |
| Car parts: belts | 4010 | **Too broad** | 1:1 | 4010 includes conveyor belts (401011, 401012, 401019), which are industrial and not car parts. **Proposal: replace with transmission belts 401031-401039.** Industrial V-belts would still be included. |

"n:1, negligible" means the HS2012 code mapped to more than one HS2022 code. The only other
targets are new headings 8524 (flat-panel display modules) and 8549 (electrical waste), which
carry very little trade for these products. The series is joined and the break is shown as a
footnote, never hidden.

## Decisions (2026-12-07)

Seif's instruction: where no official code matches the product exactly, take the best available
option. Applied in `config/watchlist.yaml` the same day. Every new code is continuous across
HS2012 and HS2022 (same code in both, checked against the UNSD correlation table).

| # | Question | Decision | Why |
|---|---|---|---|
| 1 | Split 3302? | **Yes.** Two lines: "Flavourings: food & drink" (330210) and "Flavourings: tobacco & other industry" (330290). | Food and tobacco flavours are different buyers and prices. 330290 still includes perfume, soap and cosmetic fragrance mixtures, so it is an upper bound for tobacco flavours. |
| 2 | Narrow 4010? | **Yes.** 401031, 401032, 401033, 401034, 401035, 401036, 401039 (transmission belts). | Conveyor belts are industrial, not car parts. Industrial V-belts and timing belts stay in, since HS6 cannot separate them. |
| 3 | Add 040229? | **Yes.** | Whole sweetened milk powder is the same product family. |
| 4 | Keep 190230 and 841330? | **Yes, as upper bounds.** The line notes and the report say so. | No finer HS6 code exists. Phase 4 (Eurostat CN8) can use closer EU codes: 19023010 "dried, prepared pasta (excl. stuffed)" and 84133080 "fuel, lubricating or cooling medium pumps (excl. injection pumps)". Neither isolates the product exactly. |
| 5 | Labels | Kept, with the two new flavouring lines named as above. | Rename any time: labels are display text only. |

The detailed codes for flavourings and belts were already in the cache (a 4-digit watchlist code
also downloads its 6-digit children), so only 040229 needed new calls.
