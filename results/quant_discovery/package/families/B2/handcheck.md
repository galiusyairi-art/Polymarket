# Hand check, family B2, selected config `k1_reentry_skip_chop_lb14_rv0.1_gap0.0015`

Each trade below is recomputed by small independent functions (`hand_trade_b1` / `hand_trade_b2`) that read the raw Alpaca minute bars by timestamp (not the session grid), the Yahoo futures daily closes (last close strictly before the session) and the Yahoo dividend list. P&L per contract = side x multiplier x level x (exit / entry - 1) - round-trip cost. Match = equal to the cent.

## MNQ 2026-12-14 side -1 12:30 -> 13:00 (trail)

- engine: entry 635.1800, exit 636.0300, level 26322.50, gross $-70.4497, net $-73.19 (1x), $-75.93 (2x)
- independent: {"side": -1, "pc": 640.39, "open": 641.58, "sigma": 0.006297, "upper": 645.620252, "lower": 636.357242, "px": 635.19, "signal_ok": true, "entry": 635.18, "exit": 636.03, "level": 26322.5, "gross": -70.45, "net": -73.19, "net2x": -75.93}
- **MATCH**

## MNQ 2022-04-21 side -1 14:30 -> 15:58 (flat)

- engine: entry 336.2800, exit 334.1300, level 14004.75, gross $179.0782, net $176.34 (1x), $173.60 (2x)
- independent: {"side": -1, "pc": 341.05, "open": 345.17, "sigma": 0.011352, "upper": 349.08826, "lower": 337.178509, "px": 336.2919, "signal_ok": true, "entry": 336.28, "exit": 334.13, "level": 14004.75, "gross": 179.08, "net": 176.34, "net2x": 173.6}
- **MATCH**

## MES 2026-12-14 side -1 12:30 -> 13:30 (trail)

- engine: entry 699.8500, exit 701.9075, level 7068.75, gross $-103.9076, net $-107.65 (1x), $-111.39 (2x)
- independent: {"side": -1, "pc": 705.37, "open": 707.55, "sigma": 0.004528, "upper": 710.753772, "lower": 702.176099, "px": 699.93, "signal_ok": true, "entry": 699.85, "exit": 701.9075, "level": 7068.75, "gross": -103.91, "net": -107.65, "net2x": -111.39}
- **MATCH**

## MES 2022-04-12 side -1 15:30 -> 15:58 (flat)

- engine: entry 437.0599, exit 438.3100, level 4409.00, gross $-63.0542, net $-66.79 (1x), $-70.53 (2x)
- independent: {"side": -1, "pc": 439.97, "open": 443.08, "sigma": 0.005286, "upper": 445.422188, "lower": 437.644251, "px": 437.06, "signal_ok": true, "entry": 437.0599, "exit": 438.31, "level": 4409.0, "gross": -63.05, "net": -66.79, "net2x": -70.53}
- **MATCH**

## MNQ 2021-09-14 side -1 15:30 -> 15:58 (flat)

- engine: entry 374.4000, exit 374.9900, level 15436.75, gross $-48.6522, net $-51.39 (1x), $-54.13 (2x)
- independent: {"side": -1, "pc": 376.36, "open": 377.84, "sigma": 0.004648, "upper": 379.596079, "lower": 374.6108, "px": 374.41, "signal_ok": true, "entry": 374.4, "exit": 374.99, "level": 15436.75, "gross": -48.65, "net": -51.39, "net2x": -54.13}
- **MATCH**
