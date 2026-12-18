"""1.605: the owner brain's offline training (scripts/train_owner_brain.py, the owner & advisor's spec of 18.12.2026,
Part 3) on a synthetic owner_brain_events.csv that follows polybot/owner_brain_schema.md."""
import contextlib
import csv
import datetime as dt
import importlib.util
import io
import json
import math
import os
import random
import tempfile
import unittest
import zipfile

_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts", "train_owner_brain.py")
_spec = importlib.util.spec_from_file_location("train_owner_brain", _PATH)
T = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(T)

IDENTITY = ["id", "ts", "time_ny", "day", "event_type", "sym", "decision_group_id", "mode", "entry_source", "via",
            "direction", "size_usd", "trade_ref"]
CONTEXT = ["trigger_tf", "preset", "entry_usd", "auto_exit_ceiling", "single_shot", "sig_side", "sig_tf",
           "sig_bars_ago", "sig_secs_ago", "time_in_trade_sec", "unrealized_pnl_usd", "unrealized_pnl_pct",
           "adds_so_far", "dist_to_stop_pct", "new_floor_formed_since_entry", "ceiling_fired_since_entry",
           "old_px", "new_px", "exit_reason"]
FEATURES = ["f_bid", "f_ask", "f_spread_bps", "f_book_imbalance", "f_last_pattern", "f_vol_ratio_20", "f_wick_ratio",
            "f_above_vwap", "f_dist_vwap_atr", "f_ret_5m", "f_ret_15m", "f_minutes_since_open", "f_qqq_ret_5m",
            "f_spy_above_vwap"]
OUTCOMES = ["o_pnl_usd", "o_pnl_pct", "o_win", "o_mfe_pct", "o_mae_pct", "o_exit_reason", "o_hold_sec",
            "o_markout_5m_pct", "o_fwd_15m_pct", "o_fwd_30m_pct", "o_floor_win_30m"]
COLUMNS = IDENTITY + CONTEXT + FEATURES + OUTCOMES


def _features(rng):
    bid = round(rng.uniform(5, 200), 2)
    spread = round(rng.uniform(1, 30), 2)
    return {"f_bid": bid, "f_ask": round(bid * (1 + spread / 1e4), 2), "f_spread_bps": spread,
            "f_book_imbalance": round(rng.uniform(-1, 1), 3),
            "f_last_pattern": rng.choice(["", "tweezer", "spring"]),
            "f_vol_ratio_20": "" if rng.random() < 0.1 else round(rng.uniform(0.3, 3), 3),
            "f_wick_ratio": round(rng.random(), 3), "f_above_vwap": int(rng.random() < 0.5),
            "f_dist_vwap_atr": round(rng.gauss(0, 1), 3), "f_ret_5m": round(rng.gauss(0, 0.4), 3),
            "f_ret_15m": round(rng.gauss(0, 0.8), 3), "f_minutes_since_open": rng.randint(1, 380),
            "f_qqq_ret_5m": round(rng.gauss(0, 0.2), 3), "f_spy_above_vwap": int(rng.random() < 0.5)}


def synthetic_rows(days=30, groups_per_day=10, entries_per_day=4, seed=1):
    """The owner arms the stock above VWAP and up over 15 minutes, wins when the spread is low, closes below -0.3%."""
    rng = random.Random(seed)
    rows, eid = [], 0
    start = dt.date(2026, 10, 1)
    d, made = start, 0
    while made < days:
        if d.weekday() < 5:
            made += 1
            day = d.isoformat()
            base = int(dt.datetime(d.year, d.month, d.day, 14, 30, tzinfo=dt.timezone.utc).timestamp())
            t = base
            for g in range(groups_per_day):
                t += 600
                peers = [_features(rng) for _ in range(4)]
                score = [2.5 * p["f_above_vwap"] + 2.0 * (p["f_ret_15m"] > 0) + rng.gauss(0, 1) for p in peers]
                pick = max(range(4), key=lambda i: score[i])
                gid = f"{day}-{g}"
                for i, p in enumerate(peers):
                    eid += 1
                    rows.append({"id": eid, "ts": t, "day": day, "sym": f"S{i}", "decision_group_id": gid,
                                 "event_type": "ARM" if i == pick else "UNARMED_PEER", "mode": "SIM",
                                 "trigger_tf": "1m", **p, "o_fwd_15m_pct": round(rng.gauss(0, 0.5), 3)})
            for k in range(entries_per_day):
                t += 300
                f = _features(rng)
                win = int(rng.random() < (0.85 if f["f_spread_bps"] < 12 else 0.2))
                pnl = round(rng.uniform(5, 40) if win else -rng.uniform(5, 40), 2)
                et = "ENTRY_ARMED_FLOOR" if k % 2 == 0 else "ENTRY_MANUAL_ICON"
                ref = f"sim:X{k}:{t}"
                eid += 1
                rows.append({"id": eid, "ts": t, "day": day, "sym": f"X{k}", "event_type": et, "mode": "SIM",
                             "entry_source": et.split("ENTRY_")[1], "direction": "LONG", "size_usd": 1000,
                             "trade_ref": ref, **f, "o_pnl_usd": pnl, "o_win": win, "o_pnl_pct": pnl / 10})
                for h in range(6):
                    t += 20
                    u = round(rng.gauss(0, 0.35), 3)
                    if u < -0.3:
                        et2 = "MANUAL_CLOSE" if rng.random() < 0.8 else "HOLD_TICK"
                    else:
                        et2 = "HOLD_TICK" if rng.random() > 0.03 else "MANUAL_ADD"
                    eid += 1
                    rows.append({"id": eid, "ts": t, "day": day, "sym": f"X{k}", "event_type": et2, "mode": "SIM",
                                 "trade_ref": ref, **_features(rng), "time_in_trade_sec": 20 * (h + 1),
                                 "unrealized_pnl_pct": u, "adds_so_far": 0, "dist_to_stop_pct": round(u + 1, 3),
                                 "new_floor_formed_since_entry": int(rng.random() < 0.3),
                                 "ceiling_fired_since_entry": 0})
        d += dt.timedelta(days=1)
    for r in rows:
        r["time_ny"] = r["day"] + " 10:00:00"
    return rows


def write_csv(path, rows):
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=COLUMNS, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow(r)


def run_cli(*argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = T.main([str(a) for a in argv])
    return code, out.getvalue(), err.getvalue()


class TrainOwnerBrainTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.csv = os.path.join(cls.tmp.name, "owner_brain_events.csv")
        write_csv(cls.csv, synthetic_rows())
        cls.out = os.path.join(cls.tmp.name, "out")
        cls.code, cls.stdout, cls.stderr = run_cli(cls.csv, "--out", cls.out)
        stamp = max(r["day"] for r in T.load_events(cls.csv)).replace("-", "")
        with open(os.path.join(cls.out, f"owner_brain_report_{stamp}.md"), encoding="utf-8") as fh:
            cls.report = fh.read()
        with open(os.path.join(cls.out, f"owner_brain_rules_{stamp}.json"), encoding="utf-8") as fh:
            cls.rules = json.load(fh)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_runs_and_prints_the_report(self):
        self.assertEqual(self.code, 0, self.stderr)
        self.assertIn("Graduation verdict", self.stdout)

    def test_split_is_chronological_by_day(self):
        tr, te = self.rules["train_days"], self.rules["test_days"]
        self.assertEqual((len(tr), len(te)), (18, 12))
        self.assertLess(max(tr), min(te))
        self.assertFalse(set(tr) & set(te))
        a, b = T.split_days(["2026-01-05", "2026-01-02", "2026-01-03", "2026-01-02", "2026-01-04"])
        self.assertEqual((a, b), (["2026-01-02", "2026-01-03"], ["2026-01-04", "2026-01-05"]))

    def test_selection_model_finds_the_owner_rule(self):
        s = self.rules["models"]["selection"]
        self.assertEqual(s["status"], "ok")
        top = [t["feature"] for t in s["l2"]["top5"]]
        self.assertIn("f_above_vwap", top)
        self.assertIn("f_ret_15m", top)
        self.assertTrue(all(t["coef"] > 0 for t in s["l2"]["top5"] if t["feature"] in ("f_above_vwap", "f_ret_15m")))
        self.assertGreater(s["l2"]["oos"]["auc"], 0.65)
        self.assertGreater(s["tree"]["oos"]["auc"], 0.65)
        self.assertTrue(self.rules["verdict"]["behavioral_fidelity"])

    def test_quality_and_management_models(self):
        q = self.rules["models"]["quality"]
        self.assertEqual(q["status"], "ok")
        self.assertEqual(q["l2"]["top5"][0]["feature"], "f_spread_bps")
        self.assertLess(q["l2"]["top5"][0]["coef"], 0)
        sim = q["sim"]["l2"]
        self.assertGreater(sim["selected_sum_usd"], sim["random_mean_usd"])
        self.assertLessEqual(sim["random_p5_usd"], sim["random_mean_usd"])
        self.assertLessEqual(sim["random_mean_usd"], sim["random_p95_usd"])
        self.assertIn("test:ENTRY_ARMED_FLOOR", self.rules["entry_source"])
        self.assertIn("test:ENTRY_MANUAL_ICON", self.rules["entry_source"])
        c = self.rules["models"]["close"]
        self.assertEqual(c["status"], "ok")
        self.assertEqual(c["l2"]["top5"][0]["feature"], "unrealized_pnl_pct")
        self.assertGreater(c["l2"]["oos"]["auc"], 0.8)
        self.assertTrue(self.rules["verdict"]["pass"])

    def test_report_has_thresholds_and_verdict(self):
        root = self.rules["models"]["selection"]["tree"]["root"]
        self.assertIn(f"if {root['feature']} <= {T._fmt_thr(root['threshold'])}:", self.report)
        self.assertIn("Behavioral Fidelity:** PASS", self.report)
        self.assertIn("Profitability:** PASS", self.report)
        self.assertIn("Verdict: PASS", self.report)
        self.assertIn("Shadow Twin", self.report)
        self.assertIn("ARMED_FLOOR מול MANUAL_ICON", self.report)

    def test_tiny_and_single_class_data_say_too_few_rows(self):
        rows = synthetic_rows(days=3, groups_per_day=1, entries_per_day=1, seed=3)
        for r in rows:
            if r["event_type"].startswith("ENTRY_"):
                r["o_win"] = 1
        rep = T.analyse(T.load_events(self._csv(rows, "tiny.csv")))
        for key in ("selection", "quality", "close", "add"):
            self.assertEqual(rep["models"][key]["status"], "skipped")
            self.assertIn("too few rows", rep["models"][key]["reason"])
        self.assertIn("a single class", rep["models"]["quality"]["reason"])
        self.assertFalse(rep["verdict"]["pass"])
        text = T.render_report(rep, "tiny.csv")
        self.assertIn("too few rows", text)
        self.assertIn("Verdict: NOT YET", text)
        code, _, err = run_cli(self._csv(rows, "tiny2.csv"), "--force", "--quiet", "--out", self.tmp.name)
        self.assertEqual(code, 0, err)
        one_day = [r for r in rows if r["day"] == rows[0]["day"]]        # no test day at all
        code, _, err = run_cli(self._csv(one_day, "one.csv"), "--force", "--quiet", "--out", self.tmp.name)
        self.assertEqual(code, 0, err)

    def test_zip_input(self):
        z = os.path.join(self.tmp.name, "owner-brain-20261218.zip")
        with zipfile.ZipFile(z, "w") as zf:
            zf.write(self.csv, "owner_brain_events.csv")
        out = os.path.join(self.tmp.name, "zipout")
        code, text, err = run_cli(z, "--out", out, "--quiet")
        self.assertEqual(code, 0, err)
        self.assertEqual(len(T.load_events(z)), len(T.load_events(self.csv)))
        self.assertEqual(len([f for f in os.listdir(out) if f.endswith(".json")]), 1)
        bad = os.path.join(self.tmp.name, "empty.zip")
        with zipfile.ZipFile(bad, "w") as zf:
            zf.writestr("other.csv", "a,b\n")
        self.assertEqual(run_cli(bad, "--quiet")[0], 1)

    def test_refuses_without_force(self):
        rows = synthetic_rows(days=10, groups_per_day=2, entries_per_day=2, seed=4)
        path = self._csv(rows, "short.csv")
        out = os.path.join(self.tmp.name, "refused")
        code, _, err = run_cli(path, "--out", out)
        self.assertEqual(code, 2)
        self.assertIn("refused", err)
        self.assertIn("--force", err)
        self.assertFalse(os.path.exists(out))
        self.assertEqual(run_cli(path, "--out", out, "--min-days", "10", "--quiet")[0], 0)
        self.assertEqual(run_cli(path, "--out", out, "--force", "--quiet")[0], 0)

    def test_auc_and_imputation_use_train_only(self):
        self.assertAlmostEqual(T.auc_score([0, 0, 1, 1], [0.1, 0.4, 0.35, 0.8]), 0.75)
        self.assertAlmostEqual(T.auc_score([0, 1], [0.5, 0.5]), 0.5)
        self.assertTrue(math.isnan(T.auc_score([1, 1], [0.1, 0.2])))
        tr = [{"f_x": "1"}, {"f_x": ""}, {"f_x": "3"}, {"f_x": "5"}]
        te = [{"f_x": ""}, {"f_x": "100"}]
        descs, Xtr, Xte, mean, std = T.build_design(tr, te, ["f_x"])
        self.assertEqual([d["name"] for d in descs], ["f_x", "f_x__missing"])
        self.assertEqual(descs[0]["median"], 3.0)
        self.assertEqual(Xte[0].tolist(), [3.0, 1.0])
        self.assertAlmostEqual(mean[0], 3.0)

    def _csv(self, rows, name):
        p = os.path.join(self.tmp.name, name)
        write_csv(p, rows)
        return p


if __name__ == "__main__":
    unittest.main()
