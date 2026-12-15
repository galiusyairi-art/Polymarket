# Hand check, family B1, selected config `te14:30_thr1.5%_x15:50_stop1%`

Each trade below is recomputed by small independent functions (`hand_trade_b1` / `hand_trade_b2`) that read the raw Alpaca minute bars by timestamp (not the session grid), the Yahoo futures daily closes (last close strictly before the session) and the Yahoo dividend list. P&L per contract = side x multiplier x level x (exit / entry - 1) - round-trip cost. Match = equal to the cent.

## MES 2025-04-09 side +1 14:30 -> 14:44 (stop)

- engine: entry 538.1600, exit 532.7784, level 5020.25, gross $-251.0125, net $-254.75 (1x), $-258.49 (2x)
- independent: {"side": 1, "r": 0.083364, "pc": 496.74, "entry": 538.16, "exit": 532.7784, "how": "stop 14:44", "level": 5020.25, "gross": -251.01, "net": -254.75, "net2x": -258.49}
- **MATCH**

## MNQ 2026-12-10 side -1 14:30 -> 15:50 (time)

- engine: entry 635.7000, exit 635.0200, level 26884.25, gross $57.5155, net $54.78 (1x), $52.04 (2x)
- independent: {"side": -1, "r": -0.027713, "pc": 653.84, "entry": 635.7, "exit": 635.02, "how": "time", "level": 26884.25, "gross": 57.52, "net": 54.78, "net2x": 52.04}
- **MATCH**

## MNQ 2022-03-04 side -1 14:30 -> 15:50 (time)

- engine: entry 336.8400, exit 335.6400, level 14030.50, gross $99.9679, net $97.23 (1x), $94.49 (2x)
- independent: {"side": -1, "r": -0.015749, "pc": 342.26, "entry": 336.84, "exit": 335.64, "how": "time", "level": 14030.5, "gross": 99.97, "net": 97.23, "net2x": 94.49}
- **MATCH**

## MES 2026-12-10 side -1 14:30 -> 15:50 (time)

- engine: entry 706.6600, exit 705.2900, level 7264.25, gross $70.4159, net $66.68 (1x), $62.94 (2x)
- independent: {"side": -1, "r": -0.024771, "pc": 724.64, "entry": 706.66, "exit": 705.29, "how": "time", "level": 7264.25, "gross": 70.42, "net": 66.68, "net2x": 62.94}
- **MATCH**

## MES 2021-03-01 side +1 14:30 -> 15:50 (time)

- engine: entry 390.4200, exit 389.3300, level 3809.25, gross $-53.1746, net $-56.91 (1x), $-60.65 (2x)
- independent: {"side": 1, "r": 0.026553, "pc": 380.32, "entry": 390.42, "exit": 389.33, "how": "time", "level": 3809.25, "gross": -53.17, "net": -56.91, "net2x": -60.65}
- **MATCH**
