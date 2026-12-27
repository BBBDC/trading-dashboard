#!/usr/bin/env python3
"""
test_hl_f01_adapter.py
======================
Offline unit & regression tests for `strategy_evo_lab/hl_f01_adapter.py`.
Covers all Opus CRO security, precision, idempotency, P0-1..P0-3, P1-1..P1-8, parity, and anti-lookahead rules.
"""

from __future__ import annotations

import json
import sys
import tempfile
import types
import unittest
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any, Dict, List
from unittest import mock

import numpy as np
import pandas as pd

from strategy_evo_lab import hl_f01_adapter as ad
from strategy_evo_lab import shadow_paper as sp


def _make_synthetic_1d_df(
    start_day: str,
    n_days: int,
    closes: np.ndarray,
    spread_pct: float = 0.01,
    high_override: Dict[int, float] | None = None,
    low_override: Dict[int, float] | None = None,
    open_override: Dict[int, float] | None = None,
) -> pd.DataFrame:
    dt0 = datetime.strptime(start_day, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    rows = []
    for i in range(n_days):
        dt = dt0 + timedelta(days=i)
        t_open = int(dt.timestamp())
        t_close = t_open + 86400
        c = float(closes[i])
        o = float(open_override[i]) if (open_override and i in open_override) else (float(closes[i - 1]) if i > 0 else c)
        h = float(high_override[i]) if (high_override and i in high_override) else max(o, c) * (1.0 + spread_pct)
        l = float(low_override[i]) if (low_override and i in low_override) else min(o, c) * (1.0 - spread_pct)
        rows.append((t_open, t_close, o, h, l, c, 1000.0))
    return pd.DataFrame(rows, columns=["t_open", "t_close", "o", "h", "l", "c", "v"])


class _FakeSigner(ad.TestnetSigner):
    def __init__(self, agent_address: str = "0x1111111111111111111111111111111111111111") -> None:
        self.agent_address = agent_address
        self.calls: List[Dict[str, Any]] = []

    def sign_l1_action(self, action: Dict[str, Any], nonce: int, source: str = ad.PHANTOM_AGENT_SOURCE_TESTNET) -> Dict[str, Any]:
        if source != "b":
            raise ad.SecurityViolationError(f"Unexpected source={source}")
        self.calls.append({"action": action, "nonce": nonce, "source": source})
        return {"r": "0x01", "s": "0x02", "v": 27}


class TestHLSecurityFirewall(unittest.TestCase):
    def test_endpoint_whitelist_blocks_mainnet_exchange_and_unverified_domains(self) -> None:
        self.assertEqual(ad.validate_endpoint("https://api.hyperliquid.xyz/info", "info"), ad.MAINNET_INFO_URL)
        self.assertEqual(ad.validate_endpoint("https://api.hyperliquid-testnet.xyz/info", "info"), ad.TESTNET_INFO_URL)
        self.assertEqual(ad.validate_endpoint("https://api.hyperliquid-testnet.xyz/exchange", "exchange"), ad.TESTNET_EXCHANGE_URL)
        for bad_url, purpose in [
            ("https://api.hyperliquid.xyz/exchange", "exchange"),
            ("https://hyperliquid.app/info", "info"),
            ("https://api.hyperliquid.app/exchange", "exchange"),
            ("http://api.hyperliquid-testnet.xyz/exchange", "exchange"),
            ("https://evil.example.com/info", "info"),
        ]:
            with self.assertRaises(ad.SecurityViolationError):
                ad.validate_endpoint(bad_url, purpose)

    def test_inverted_env_secret_filter_p1_7(self) -> None:
        for bad_var in (
            "HL_MAINNET_PRIVATE_KEY",
            "HYPERLIQUID_PRIVATE_KEY",
            "HL_MY_MAINNET_SEED",
            "HL_SECRET_KEY",
            "HL_AGENT_PRIVATE_KEY",
            "HYPERLIQUID_API_SECRET",
            "MAINNET_HL_KEY",
            "HL_PK",
        ):
            with self.assertRaises(ad.SecurityViolationError, msg=f"Should block {bad_var}"):
                ad.assert_no_mainnet_keys_in_env({bad_var: "0xdeadbeef"})
        # Only dedicated Testnet agent key + non-secret account address allowed
        ad.assert_no_mainnet_keys_in_env({
            "HL_MAINNET_PRIVATE_KEY": "   ",
            "HL_TESTNET_AGENT_PRIVATE_KEY": "0x1234",
            "HL_TESTNET_ACCOUNT_ADDRESS": "0xabcd",
        })

    def test_http_transport_forbids_redirects_and_non_200_p1_7(self) -> None:
        fake_resp = mock.Mock(status_code=302)
        with mock.patch("strategy_evo_lab.hl_f01_adapter.requests.post", return_value=fake_resp) as m_post:
            with self.assertRaises(ConnectionError):
                ad._default_http_post(ad.MAINNET_INFO_URL, {"type": "meta"})
            self.assertFalse(m_post.call_args.kwargs["allow_redirects"])

    def test_eip712_signer_source_lock_and_int_v_p1_1(self) -> None:
        signer = ad.EIP712TestnetSigner("0x" + "1" * 64)
        with self.assertRaises(ad.SecurityViolationError):
            signer.sign_l1_action({"type": "order"}, nonce=1, source="a")

        # Mock msgpack, eth_account, eth_utils to test exact wire contract including integer `v`
        fake_msgpack = types.SimpleNamespace(packb=lambda x: b"packed")
        fake_signed = types.SimpleNamespace(r=0x123, s=0x456, v=28)
        captured: Dict[str, Any] = {}

        def fake_encode(full_message: Dict[str, Any]):
            captured["typed_data"] = full_message
            return "signable"

        fake_acct = types.SimpleNamespace(
            from_key=lambda k: types.SimpleNamespace(address="0xagent"),
            sign_message=lambda msg, private_key: fake_signed,
        )
        fake_eth_account = types.ModuleType("eth_account")
        fake_eth_account.Account = fake_acct  # type: ignore
        fake_eth_messages = types.ModuleType("eth_account.messages")
        fake_eth_messages.encode_typed_data = fake_encode  # type: ignore
        fake_eth_utils = types.ModuleType("eth_utils")
        fake_eth_utils.keccak = lambda b: b"\xaa" * 32  # type: ignore

        with mock.patch.dict(sys.modules, {
            "msgpack": fake_msgpack,
            "eth_account": fake_eth_account,
            "eth_account.messages": fake_eth_messages,
            "eth_utils": fake_eth_utils,
        }):
            sig = signer.sign_l1_action({"type": "order"}, nonce=12345, source="b")
        self.assertIs(type(sig["v"]), int)
        self.assertEqual(sig["v"], 28)
        self.assertEqual(captured["typed_data"]["message"]["source"], "b")
        self.assertEqual(captured["typed_data"]["domain"]["chainId"], 1337)

    def test_testnet_executor_rejects_mainnet_urls_and_master_wallet_key(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tn_info = ad.HyperliquidInfoClient(ad.TESTNET_INFO_URL, post_fn=lambda u, p: {})
            mn_info = ad.HyperliquidInfoClient(ad.MAINNET_INFO_URL, post_fn=lambda u, p: {})
            store = ad.OrderIntentStore(Path(td))
            with self.assertRaises(ad.SecurityViolationError):
                ad.HyperliquidTestnetExecutor(tn_info, store, exchange_url="https://api.hyperliquid.xyz/exchange")
            with self.assertRaises(ad.SecurityViolationError):
                ad.HyperliquidTestnetExecutor(mn_info, store, exchange_url=ad.TESTNET_EXCHANGE_URL)
            with self.assertRaises(ad.SecurityViolationError):
                ad.HyperliquidTestnetExecutor(
                    tn_info, store,
                    signer=_FakeSigner(agent_address="0xABCD"),
                    account_address="0xabcd",
                )


class TestHLRoundingAndWireFormat(unittest.TestCase):
    def test_round_hl_size_floors_strictly(self) -> None:
        self.assertEqual(ad.round_hl_size(12.999, 0), Decimal("12"))
        self.assertEqual(ad.round_hl_size(1.999, 2), Decimal("1.99"))
        self.assertEqual(ad.round_hl_size(0.1239, 3), Decimal("0.123"))
        self.assertEqual(ad.round_hl_size(0.12349, 4), Decimal("0.1234"))
        self.assertEqual(ad.round_hl_size(0.123459, 5), Decimal("0.12345"))
        self.assertEqual(ad.round_hl_size(0.000009, 5), Decimal("0"))

    def test_round_hl_price_official_rules_and_wire(self) -> None:
        self.assertEqual(ad.hl_float_to_wire(ad.round_hl_price(49774.123, 5)), "49774")
        self.assertEqual(ad.hl_float_to_wire(ad.round_hl_price(123456.78, 5)), "123457")
        self.assertEqual(ad.hl_float_to_wire(ad.round_hl_price(1595.87, 4)), "1595.9")
        self.assertEqual(ad.hl_float_to_wire(ad.round_hl_price(60.4356, 2)), "60.436")
        self.assertEqual(ad.hl_float_to_wire(ad.round_hl_price(0.806584, 0)), "0.80658")
        self.assertEqual(ad.hl_float_to_wire(ad.round_hl_price(0.000123456, 0)), "0.000123")
        self.assertEqual(ad.hl_float_to_wire(ad.round_hl_price(99.9999, 2)), "100")
        self.assertEqual(ad.hl_float_to_wire(ad.round_hl_price(60.4356, 2, mode="floor")), "60.435")
        self.assertEqual(ad.hl_float_to_wire(ad.round_hl_price(60.4351, 2, mode="ceil")), "60.436")
        self.assertEqual(ad.hl_float_to_wire(Decimal("1E-5")), "0.00001")
        self.assertEqual(ad.hl_float_to_wire(Decimal("-0.00")), "0")

    def test_min_notional_check(self) -> None:
        self.assertFalse(ad.check_min_notional(Decimal("0.0001"), Decimal("50000"), reduce_only=False))
        self.assertTrue(ad.check_min_notional(Decimal("0.0002"), Decimal("50000"), reduce_only=False))
        self.assertTrue(ad.check_min_notional(Decimal("0.0001"), Decimal("50000"), reduce_only=True))


class TestL2BookSlippage(unittest.TestCase):
    def test_buy_and_sell_vwap_slippage_deep_and_exhausted(self) -> None:
        book = {
            "coin": "BTC", "time": 1,
            "bids": [(100.0, 10.0), (99.0, 20.0)],
            "asks": [(101.0, 5.0), (102.0, 10.0)],
        }
        res_buy = ad.estimate_l2_fill_slippage(book, "BUY", 709.0)
        self.assertAlmostEqual(res_buy["vwap_px"], 709.0 / 7.0, places=9)
        self.assertAlmostEqual(res_buy["slippage_vs_mid_bps"], (709.0 / 7.0 - 100.5) / 100.5 * 10000.0, places=5)
        self.assertEqual(res_buy["levels_consumed"], 2)
        self.assertFalse(res_buy["book_exhausted"])

        res_sell = ad.estimate_l2_fill_slippage(book, "SELL", 1990.0)
        self.assertAlmostEqual(res_sell["vwap_px"], 99.5, places=9)
        self.assertAlmostEqual(res_sell["slippage_vs_mid_bps"], (100.5 - 99.5) / 100.5 * 10000.0, places=5)

        res_ex = ad.estimate_l2_fill_slippage(book, "BUY", 5000.0)
        self.assertTrue(res_ex["book_exhausted"])
        self.assertGreater(res_ex["unfilled_usd"], 3000.0)


class TestIdempotencyReduceOnlyAndReconciliation(unittest.TestCase):
    def test_cloid_deterministic_format_and_epoch_isolation(self) -> None:
        c1 = ad.make_deterministic_cloid(ad.STRATEGY_ID, 20261227, "BTC", "ENTRY", 1, env_epoch="EP1")
        c2 = ad.make_deterministic_cloid(ad.STRATEGY_ID, 20261227, "btc", "entry", 1, env_epoch="EP1")
        c3 = ad.make_deterministic_cloid(ad.STRATEGY_ID, 20261227, "BTC", "ENTRY", 1, env_epoch="EP2")
        self.assertEqual(c1, c2)
        self.assertNotEqual(c1, c3)
        self.assertTrue(c1.startswith("0x") and len(c1) == 34)

    def test_explicit_order_status_mapping_p1_3(self) -> None:
        self.assertEqual(ad._map_exchange_order_status("filled"), "FILLED")
        self.assertEqual(ad._map_exchange_order_status("open"), "OPEN_RESTING")
        self.assertEqual(ad._map_exchange_order_status("triggered"), "TRIGGERED")
        self.assertEqual(ad._map_exchange_order_status("rejected"), "REJECTED")
        self.assertEqual(ad._map_exchange_order_status("marginCanceled"), "CANCELLED")
        self.assertEqual(ad._map_exchange_order_status("someFutureUnknownStatus"), "UNKNOWN_HALT")

    def test_crash_recovery_rejected_no_resend_and_tristate_unknown_p1_2(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            store = ad.OrderIntentStore(Path(td))
            cloid = ad.make_deterministic_cloid(ad.STRATEGY_ID, 20261227, "BTC", "ENTRY", 1, env_epoch="TESTNET0")
            created, _ = store.claim(cloid, {"coin": "BTC", "action": "ENTRY"})
            self.assertTrue(created)
            created2, _ = store.claim(cloid, {"coin": "BTC", "action": "ENTRY"})
            self.assertFalse(created2)

            send_calls = 0

            def info_found(url: str, payload: Dict[str, Any]) -> Any:
                if payload["type"] == "orderStatus" and payload["oid"] == cloid:
                    return {"status": "order", "order": {"status": "filled", "cloid": cloid, "order": {"origSz": "0.01"}}}
                return []

            def transport_ok(url: str, payload: Dict[str, Any]) -> Any:
                nonlocal send_calls
                send_calls += 1
                return {"status": "ok", "response": {"data": {"statuses": [{"filled": {"totalSz": "0.01"}}]}}}

            ex = ad.HyperliquidTestnetExecutor(
                ad.HyperliquidInfoClient(ad.TESTNET_INFO_URL, post_fn=info_found),
                store, signer=_FakeSigner(), transport=transport_ok, account_address="0xacct",
            )
            res = ex.submit_entry_order(
                coin="BTC", asset_id=3, sz_decimals=5, direction=1, size=0.01, ref_price=50000.0,
                day_id=20261227, equity_usd=10000.0, current_gross=0.0,
                halted=False, reconcile_halted=False, daily_loss_blocked=False,
            )
            self.assertTrue(res["reused"])
            self.assertFalse(res["dispatched"])
            self.assertEqual(res["intent"]["status"], "FILLED")
            self.assertEqual(send_calls, 1)  # Only updateLeverage; order itself NEVER re-sent!

            # REJECTED cloid must NOT re-dispatch on same seq!
            cloid_rej = ad.make_deterministic_cloid(ad.STRATEGY_ID, 20261227, "ETH", "ENTRY", 1, seq=0, env_epoch="TESTNET0")
            store.claim(cloid_rej, {"coin": "ETH"})
            store.update_status(cloid_rej, "REJECTED")
            res_rej = ex.submit_entry_order(
                coin="ETH", asset_id=4, sz_decimals=4, direction=1, size=0.1, ref_price=2000.0,
                day_id=20261227, equity_usd=10000.0, current_gross=0.0,
                halted=False, reconcile_halted=False, daily_loss_blocked=False, seq=0,
            )
            self.assertTrue(res_rej["reused"])
            self.assertFalse(res_rej["dispatched"])

            # Tri-state UNKNOWN (exchange API error) MUST block first dispatch!
            def info_err(url: str, payload: Dict[str, Any]) -> Any:
                raise ConnectionError("API down")

            ex_unk = ad.HyperliquidTestnetExecutor(
                ad.HyperliquidInfoClient(ad.TESTNET_INFO_URL, post_fn=info_err, retries=1),
                store, signer=_FakeSigner(), transport=transport_ok, account_address="0xacct",
            )
            res_unk = ex_unk.submit_entry_order(
                coin="SOL", asset_id=0, sz_decimals=2, direction=1, size=1.0, ref_price=60.0,
                day_id=20261227, equity_usd=10000.0, current_gross=0.0,
                halted=False, reconcile_halted=False, daily_loss_blocked=False,
            )
            self.assertFalse(res_unk["dispatched"])
            self.assertTrue(res_unk["needs_manual_check"])
            self.assertEqual(res_unk["reconcile_state"], "UNKNOWN")

    def test_fail_closed_leverage_and_self_computed_gross_cap_p1_5(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            calls = []

            def transport_lev_err(url: str, payload: Dict[str, Any]) -> Any:
                calls.append(payload["action"]["type"])
                return {"status": "err", "response": "bad leverage"}

            ex = ad.HyperliquidTestnetExecutor(
                ad.HyperliquidInfoClient(ad.TESTNET_INFO_URL, post_fn=lambda u, p: [] if p["type"] != "orderStatus" else {"status": "unknown"}),
                ad.OrderIntentStore(Path(td)), signer=_FakeSigner(), transport=transport_lev_err, account_address="0xacct",
            )
            with self.assertRaises(RuntimeError):
                ex.submit_entry_order(
                    coin="BTC", asset_id=3, sz_decimals=5, direction=1, size=0.01, ref_price=50000.0,
                    day_id=20261227, equity_usd=10000.0, current_gross=0.0,
                    halted=False, reconcile_halted=False, daily_loss_blocked=False,
                )
            self.assertEqual(calls, ["updateLeverage"])  # Order NEVER dispatched!

            # Oversized order (0.3 * 50000 = $15,000 > $10,000 equity) rejected by self-computed gross cap!
            with self.assertRaises(RuntimeError):
                ex.submit_entry_order(
                    coin="BTC", asset_id=3, sz_decimals=5, direction=1, size=0.3, ref_price=50000.0,
                    day_id=20261227, equity_usd=10000.0, current_gross=0.0,
                    halted=False, reconcile_halted=False, daily_loss_blocked=False,
                )
            # NaN rejected
            with self.assertRaises(ValueError):
                ex.submit_entry_order(
                    coin="BTC", asset_id=3, sz_decimals=5, direction=1, size=0.01, ref_price=float("nan"),
                    day_id=20261227, equity_usd=10000.0, current_gross=0.0,
                    halted=False, reconcile_halted=False, daily_loss_blocked=False,
                )

    def test_reduce_only_sl_buffer_and_protective_preservation_p1_4(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            dispatched: List[Dict[str, Any]] = []

            def info_post(url: str, payload: Dict[str, Any]) -> Any:
                if payload["type"] == "orderStatus":
                    return {"status": "unknownOid"}
                if payload["type"] == "frontendOpenOrders":
                    return [
                        {"coin": "BTC", "oid": 101, "reduceOnly": False, "isTrigger": False, "orderType": "Limit"},
                        {"coin": "BTC", "oid": 102, "reduceOnly": True, "isTrigger": True, "orderType": "Stop Market"},
                        {"coin": "ETH", "oid": 103, "reduceOnly": True, "isTrigger": False, "orderType": "Limit"},
                        {"coin": "SOL", "oid": 104, "reduceOnly": False, "isTrigger": True, "orderType": "Stop Limit"},  # non-RO trigger -> CANCEL!
                        {"coin": "BNB", "oid": 105, "reduceOnly": False, "isTrigger": False, "isPositionTpsl": True, "orderType": "Stop Limit"},
                    ]
                return []

            def transport(url: str, payload: Dict[str, Any]) -> Any:
                dispatched.append(payload["action"])
                return {"status": "ok", "response": {"data": {"statuses": [{"filled": {"totalSz": "0.01"}}]}}}

            ex = ad.HyperliquidTestnetExecutor(
                ad.HyperliquidInfoClient(ad.TESTNET_INFO_URL, post_fn=info_post),
                ad.OrderIntentStore(Path(td)), signer=_FakeSigner(), transport=transport, account_address="0xacct",
            )
            ex.submit_protective_sl_order(
                coin="BTC", asset_id=3, sz_decimals=5, position_direction=1,
                size=0.01, stop_price=48000.0, day_id=20261227,
            )
            sl_w = dispatched[0]["orders"][0]
            self.assertTrue(sl_w["r"])
            self.assertEqual(sl_w["t"]["trigger"]["triggerPx"], "48000")
            # Aggressive 10% limit buffer below long stop trigger: 48000 * 0.90 = 43200
            self.assertEqual(sl_w["p"], "43200")

            meta = {"BTC": {"asset_id": 3}, "ETH": {"asset_id": 4}, "SOL": {"asset_id": 0}, "BNB": {"asset_id": 6}}
            c_res = ex.cancel_non_protective_orders("0xacct", meta)
            self.assertEqual(sorted(c_res["cancelled_oids"]), [101, 104])
            self.assertEqual(sorted(c_res["preserved_protective_oids"]), [102, 103, 105])

    def test_strict_stop_coverage_in_reconcile_p1_4(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tn_meta = {"SOL": {"asset_id": 0, "sz_decimals": 2}, "BTC": {"asset_id": 3, "sz_decimals": 5}}

            # Take-profit order alone does NOT satisfy protective stop requirement!
            def info_tp_only(url: str, payload: Dict[str, Any]) -> Any:
                if payload["type"] == "clearinghouseState":
                    return {"assetPositions": [{"position": {"coin": "BTC", "szi": "0.02"}}]}
                return [{"coin": "BTC", "oid": 5, "reduceOnly": True, "isTrigger": True, "orderType": "Take Profit Market", "side": "A", "sz": "0.02"}]

            ex = ad.HyperliquidTestnetExecutor(
                ad.HyperliquidInfoClient(ad.TESTNET_INFO_URL, post_fn=info_tp_only),
                ad.OrderIntentStore(Path(td)), signer=_FakeSigner(), transport=lambda u, p: {}, account_address="0xacct",
            )
            rec = ex.reconcile_testnet_positions({"BTC": {"direction": 1, "hl_size": 0.02}}, "0xacct", tn_meta)
            self.assertFalse(rec["ok"])
            self.assertEqual(rec["deviations"][0]["issue"], "MISSING_PROTECTIVE_REDUCE_ONLY_STOP")

            # Proper Stop Market closing side "A" full size passes AND missing XRP is tolerated!
            def info_good_sl(url: str, payload: Dict[str, Any]) -> Any:
                if payload["type"] == "clearinghouseState":
                    return {"assetPositions": [{"position": {"coin": "BTC", "szi": "0.02"}}]}
                return [{"coin": "BTC", "oid": 6, "reduceOnly": True, "isTrigger": True, "orderType": "Stop Market", "side": "A", "sz": "0.02"}]

            ex_ok = ad.HyperliquidTestnetExecutor(
                ad.HyperliquidInfoClient(ad.TESTNET_INFO_URL, post_fn=info_good_sl),
                ad.OrderIntentStore(Path(td)), signer=_FakeSigner(), transport=lambda u, p: {}, account_address="0xacct",
            )
            rec_ok = ex_ok.reconcile_testnet_positions(
                {"BTC": {"direction": 1, "hl_size": 0.02}, "XRP": {"direction": 1, "hl_size": 50.0}},
                "0xacct", tn_meta,
            )
            self.assertTrue(rec_ok["ok"])
            self.assertIn("XRP", rec_ok["unlisted_on_testnet"])


class TestOpusP0FixesAndCoreInvariants(unittest.TestCase):
    def test_p0_1_daily_block_and_dd_unlock_no_false_reconcile_halt(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            state_dir = Path(td)
            n = 65
            closes = np.full(n, 100.0)
            # Trigger breakout on bar 42 -> entry on day 43, stays open ~10 bars then exits around day 53
            closes[42:53] = np.linspace(105.0, 115.0, 11)
            closes[53:] = 95.0  # drops below 15d exit channel so both sides go flat!
            df = _make_synthetic_1d_df("2026-10-01", n, closes, spread_pct=0.008)
            bars_map = {c: ad._df_to_asset_bars(c, df) for c in ad.HL_MAJORS}
            meta = {c: {"asset_id": i, "sz_decimals": 3} for i, c in enumerate(ad.HL_MAJORS)}
            anchor_day = int(bars_map["BTC"].day_id[41])
            ad.init_adapter_state(state_dir, anchor_day=anchor_day, ref_equity_usd=100000.0, overwrite=True)
            state = json.loads((state_dir / "state.json").read_text())

            # Case A: Daily-loss-block suppresses entry on day 43 -> Day 44+ MUST NOT false-halt!
            day43 = int(bars_map["BTC"].day_id[43])
            state["daily_loss_blocked_day"] = day43
            for i in range(42, 60):
                d = int(bars_map["BTC"].day_id[i])
                dl = ad._step_hl_dryrun_one_day(state, bars_map, meta, d, info_client=None, offline=True)
                self.assertFalse(state["reconcile_halted"], f"False reconcile halt on day {d}: {state['reconcile_halt_reason']}")
                self.assertEqual(dl["engine_mismatches"], 0)
            # Once both sides went flat, diverged coins should clear cleanly!
            self.assertEqual(state["parity_diverged_coins"], [])

            # Case B: DD-Halt -> Unlock -> NO re-halt while engine holds halted-period position!
            state_dir2 = Path(td) / "s2"
            ad.init_adapter_state(state_dir2, anchor_day=anchor_day, ref_equity_usd=100000.0, overwrite=True)
            st2 = json.loads((state_dir2 / "state.json").read_text())
            st2["halted"] = True
            st2["halt_reason"] = "DD_KILL_SWITCH_10PCT(10.5%)"
            ad._step_hl_dryrun_one_day(st2, bars_map, meta, int(bars_map["BTC"].day_id[42]), None, offline=True)
            ad._step_hl_dryrun_one_day(st2, bars_map, meta, day43, None, offline=True)
            self.assertEqual(len(st2["parity_diverged_coins"]), 5)
            ad._atomic_write_json(state_dir2 / "state.json", st2)
            # Unlock mid-trade!
            ad.unlock_kill_switch(state_dir2, confirm=True, reason="Test unlock mid-trade")
            st2 = json.loads((state_dir2 / "state.json").read_text())
            for i in range(44, 52):
                d = int(bars_map["BTC"].day_id[i])
                ad._step_hl_dryrun_one_day(st2, bars_map, meta, d, None, offline=True)
                self.assertFalse(st2["reconcile_halted"], f"Re-halted after unlock on day {d}")

    def test_p0_2_gate_rejects_backdated_stale_and_funding_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            state_dir = Path(td)
            bn_dir = Path(td) / "bn"
            bn_dir.mkdir()
            n = 45
            closes = np.full(n, 100.0)
            df = _make_synthetic_1d_df("2026-10-01", n, closes, spread_pct=0.01)
            # Init backdated state (anchor before latest day)
            anchor_d = int(ad._df_to_asset_bars("BTC", df).day_id[40])
            ad.init_adapter_state(state_dir, anchor_day=anchor_d, ref_equity_usd=10000.0, overwrite=True)
            cache_dir = state_dir / "candles_cache"
            cache_dir.mkdir(parents=True)
            for c in ad.HL_MAJORS:
                df.to_parquet(cache_dir / f"{c}_1d.parquet", index=False)

            now_ts = int(df["t_close"].iloc[-1]) + 3600
            # Run offline with EMPTY Binance dir -> days added to `pending_parity_days` (NOT frozen!)
            ad.sync_dry_run(state_dir, offline=True, now_ts=now_ts, binance_dir=bn_dir)
            st = ad.get_adapter_status(state_dir)
            self.assertEqual(st["mode"], "REPLAY_BACKDATED")
            self.assertEqual(st["gate_30d"]["consecutive_clean_reconcile_days"], 0)
            self.assertFalse(st["gate_30d"]["gate_30d_passed"])
            self.assertGreater(len(st["pending_parity_days"]), 0)

            # Populate Binance cache and re-sync -> pending days clear cleanly!
            for c in ad.HL_MAJORS:
                df.to_parquet(bn_dir / f"{c}USDT.parquet", index=False)
            ad.sync_dry_run(state_dir, offline=True, now_ts=now_ts, binance_dir=bn_dir)
            st2 = ad.get_adapter_status(state_dir)
            self.assertEqual(st2["pending_parity_days"], [])
            self.assertGreater(st2["gate_30d"]["signal_parity_total"], 0)

    def test_p0_3_non_tautological_parity_catches_5pct_price_error(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            bn_dir = Path(td)
            n = 50
            # Case 1: 5% (500 bps) price error flipping signal -> MUST be UNEXPLAINED_SIGNAL_MISMATCH!
            closes_bn = np.full(n, 100.0)
            closes_hl_bad = np.full(n, 100.0)
            closes_hl_bad[45] = 105.0
            df_bn = _make_synthetic_1d_df("2026-10-01", n, closes_bn, spread_pct=0.005)
            df_hl_bad = _make_synthetic_1d_df("2026-10-01", n, closes_hl_bad, spread_pct=0.005)
            df_bn.to_parquet(bn_dir / "BTCUSDT.parquet", index=False)

            # Case 2: Large close divergence (100 bps) even with matching signal -> MUST be UNEXPLAINED!
            closes_hl_big_match = np.full(n, 100.0)
            closes_hl_big_match[45] = 101.0  # 100 bps off, no breakout (spread=0.02 -> high~102)
            df_bn_m = _make_synthetic_1d_df("2026-10-01", n, closes_bn, spread_pct=0.02)
            df_hl_m = _make_synthetic_1d_df("2026-10-01", n, closes_hl_big_match, spread_pct=0.02)
            df_bn_m.to_parquet(bn_dir / "SOLUSDT.parquet", index=False)

            # Case 3: Genuine tiny boundary flip (10 bps diff) -> EXPLAINED_VENUE_PRICE_BOUNDARY!
            closes_hl_b = np.full(n, 100.0)
            closes_bn_b = np.full(n, 100.0)
            closes_hl_b[45] = 100.80
            closes_bn_b[45] = 100.70  # ~9.9 bps diff
            df_hl_b = _make_synthetic_1d_df("2026-10-01", n, closes_hl_b, spread_pct=0.005)
            df_bn_b = _make_synthetic_1d_df("2026-10-01", n, closes_bn_b, spread_pct=0.005)
            df_bn_b.to_parquet(bn_dir / "ETHUSDT.parquet", index=False)

            bars_map = {
                "BTC": ad._df_to_asset_bars("BTC", df_hl_bad),
                "SOL": ad._df_to_asset_bars("SOL", df_hl_m),
                "ETH": ad._df_to_asset_bars("ETH", df_hl_b),
            }
            target_day = int(bars_map["BTC"].day_id[45])
            rows = {r["coin"]: r for r in ad.check_binance_hl_signal_parity(bars_map, target_day, binance_dir=bn_dir)}
            self.assertEqual(rows["BTC"]["status"], "UNEXPLAINED_SIGNAL_MISMATCH")
            self.assertEqual(rows["SOL"]["status"], "UNEXPLAINED_SIGNAL_MISMATCH")
            self.assertEqual(rows["ETH"]["status"], "EXPLAINED_VENUE_PRICE_BOUNDARY")

            # G-2: NaN close MUST yield UNEXPLAINED_SIGNAL_MISMATCH (never silently MATCH!)
            fake_nan_hl = {"day": target_day, "close": float("nan"), "entry_sig": 0, "exit_sig": 0, "atr14": 1.0, "daily_atr20": 1.0,
                           "long_thresh": 110.0, "short_thresh": 90.0, "exit_long_thresh": 95.0, "exit_short_thresh": 105.0}
            fake_ok_bn = {**fake_nan_hl, "close": 100.0}
            with mock.patch.object(ad, "_compute_f01_features_for_day", side_effect=[fake_nan_hl, fake_ok_bn]):
                res_nan = ad.check_binance_hl_signal_parity({"BTC": bars_map["BTC"]}, target_day, binance_dir=bn_dir)
                self.assertEqual(res_nan[0]["status"], "UNEXPLAINED_SIGNAL_MISMATCH")

    def test_p1_8_overwrite_refused_on_halt_and_day_misaligned_shadow(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            sd = Path(td)
            ad.init_adapter_state(sd, anchor_day=20261226, overwrite=True)
            st = json.loads((sd / "state.json").read_text())
            st["halted"] = True
            ad._atomic_write_json(sd / "state.json", st)
            with self.assertRaises(RuntimeError):
                ad.init_adapter_state(sd, anchor_day=20261227, overwrite=True)
            with self.assertRaises(RuntimeError):
                ad.init_adapter_state(sd, anchor_day=20261227, overwrite=True, confirm=True, reason="  ")
            ad.init_adapter_state(sd, anchor_day=20261227, overwrite=True, confirm=True, reason="Reset after review")

            # Shadow day misaligned check
            sh_p = sd / "shadow.json"
            sh_p.write_text(json.dumps({"sleeves": {"SLEEVE_A_CRYPTO_MAJORS": {"last_processed_day": 20261226, "open_positions": {}}}}))
            rec = ad.reconcile_with_shadow_paper({"last_processed_day": 20261227, "open_positions": {}}, [], shadow_state_path=sh_p)
            self.assertEqual(rec["status"], "DAY_MISALIGNED")

    def test_unfinished_1d_candle_stripped_before_cache(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            t0 = int(datetime(2026, 12, 25, 0, 0, tzinfo=timezone.utc).timestamp())
            t1 = t0 + 86400
            client = ad.HyperliquidInfoClient(ad.MAINNET_INFO_URL, post_fn=lambda u, p: [
                {"t": t0 * 1000, "o": "100", "h": "105", "l": "99", "c": "104", "v": "10"},
                {"t": t1 * 1000, "o": "104", "h": "120", "l": "103", "c": "119", "v": "5"},
            ])
            df = client.fetch_closed_1d_candles("BTC", now_ts=t1 + 3600, cache_dir=Path(td))
            self.assertEqual(len(df), 1)
            self.assertEqual(len(pd.read_parquet(Path(td) / "BTC_1d.parquet")), 1)

    def test_hourly_funding_window_exact_24h(self) -> None:
        day_open = int(datetime(2026, 12, 25, 0, 0, tzinfo=timezone.utc).timestamp())
        records = [{"time": day_open * 1000, "fundingRate": "0.999"}]
        for h in range(1, 25):
            records.append({"time": (day_open + h * 3600) * 1000, "fundingRate": "0.0001"})
        client = ad.HyperliquidInfoClient(ad.MAINNET_INFO_URL, post_fn=lambda u, p: records)
        f_sum, n_h, src = client.fetch_hourly_funding_24h("BTC", day_open)
        self.assertEqual(src, "hl_hourly_api")
        self.assertEqual(n_h, 24)
        self.assertAlmostEqual(f_sum, 24 * 0.0001, places=10)

    def test_multi_day_dryrun_matches_engine_simulate_asset(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            state_dir = Path(td)
            n = 75
            rng = np.random.default_rng(7)
            closes = 100.0 * np.cumprod(1.0 + rng.normal(0.002, 0.02, size=n))
            closes[35:50] = np.linspace(closes[34], closes[34] * 1.30, 15)
            closes[50:70] = np.linspace(closes[49], closes[49] * 0.70, 20)
            df = _make_synthetic_1d_df("2026-09-01", n, closes, spread_pct=0.01)
            bars_map = {c: ad._df_to_asset_bars(c, df) for c in ad.HL_MAJORS}
            meta = {c: {"asset_id": i, "sz_decimals": 4} for i, c in enumerate(ad.HL_MAJORS)}
            anchor_day = int(bars_map["BTC"].day_id[34])
            ad.init_adapter_state(state_dir, anchor_day=anchor_day, ref_equity_usd=100000.0, overwrite=True)
            state = json.loads((state_dir / "state.json").read_text())
            for idx in range(35, 65):
                d = int(bars_map["BTC"].day_id[idx])
                dl = ad._step_hl_dryrun_one_day(state, bars_map, meta, d, info_client=None, offline=True)
                self.assertEqual(dl["engine_mismatches"], 0, f"Mismatch on day {d}")
            self.assertFalse(state["reconcile_halted"])
            self.assertEqual(state["unexplained_position_deviations"], 0)

    def test_shadow_paper_freeze_hash_unchanged(self) -> None:
        self.assertTrue(sp.compute_freeze_hash().startswith("d780c0b78c9c0fda"))


if __name__ == "__main__":
    unittest.main()
