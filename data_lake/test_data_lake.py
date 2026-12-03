#!/usr/bin/env python3
"""Unit tests for binance_1m_downloader and timeframe_aggregator."""

import hashlib
import io
import tempfile
import unittest
import zipfile
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq

from data_lake.alpaca_1m_downloader import (
    aggregate_us_timeframes,
    is_us_rth,
    parse_alpaca_bars,
)
from data_lake.binance_1m_downloader import (
    PARQUET_SCHEMA,
    normalize_binance_ts_to_sec,
    parse_kline_zip,
    verify_sha256,
)
from data_lake.dukascopy_1m_downloader import (
    RECORD_STRUCT,
    fx_trading_day_start_utc,
    merge_bid_ask_mid,
    parse_bi5_candles,
)
from data_lake.timeframe_aggregator import aggregate_symbol_tf


class TestDataLake(unittest.TestCase):
    def test_timestamp_normalization_ms_and_us(self):
        # 2017-08-17 04:00:00 UTC in ms
        self.assertEqual(normalize_binance_ts_to_sec(1502942400000), 1502942400)
        # 2025-01-01 00:00:00 UTC in microseconds
        self.assertEqual(normalize_binance_ts_to_sec(1735689600000000), 1735689600)
        # Already in seconds
        self.assertEqual(normalize_binance_ts_to_sec(1735689600), 1735689600)

    def test_checksum_and_zip_parse_with_header(self):
        csv_body = (
            "open_time,open,high,low,close,volume,close_time,quote_volume,count,taker_buy_volume,taker_buy_quote_volume,ignore\n"
            "1735689600000000,100.0,105.0,99.0,104.0,10.0,1735689659999999,1020.0,5,6.0,612.0,0\n"
            "1735689660000000,104.0,106.0,103.0,105.5,12.0,1735689719999999,1254.0,8,7.0,730.0,0\n"
        )
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("BTCUSDT-1m-2025-01-01.csv", csv_body)
        zip_bytes = buf.getvalue()
        sha = hashlib.sha256(zip_bytes).hexdigest()
        self.assertTrue(verify_sha256(zip_bytes, f"{sha}  BTCUSDT-1m-2025-01-01.zip\n"))
        self.assertFalse(verify_sha256(zip_bytes, "0" * 64))

        tbl = parse_kline_zip(zip_bytes)
        self.assertEqual(tbl.num_rows, 2)
        self.assertEqual(tbl.column("t").to_pylist(), [1735689600, 1735689660])
        self.assertEqual(tbl.column("trades").to_pylist(), [5, 8])

    def test_gap_safe_utc_aggregation_and_weekly_monday_alignment(self):
        # 2024-01-01 00:00:00 UTC is a Monday (1704067200)
        mon_00 = 1704067200
        # Create 4 bars in hour 0 (missing minute 2 -> gap!) and 2 bars in hour 1
        rows = [
            {"t": mon_00 + 0, "o": 100.0, "h": 102.0, "l": 99.0, "c": 101.0, "v": 1.0, "qv": 100.0, "trades": 2},
            {"t": mon_00 + 60, "o": 101.0, "h": 105.0, "l": 100.0, "c": 104.0, "v": 2.0, "qv": 205.0, "trades": 3},
            # gap at +120
            {"t": mon_00 + 180, "o": 104.0, "h": 104.5, "l": 98.0, "c": 102.5, "v": 1.5, "qv": 150.0, "trades": 4},
            # Next 1h bucket: mon_00 + 3600
            {"t": mon_00 + 3600, "o": 102.5, "h": 103.0, "l": 102.0, "c": 102.8, "v": 0.5, "qv": 51.0, "trades": 1},
        ]
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "1m.parquet"
            out_1h = Path(td) / "1h.parquet"
            out_1w = Path(td) / "1w.parquet"
            pq.write_table(pa.Table.from_pylist(rows, schema=PARQUET_SCHEMA), src)

            n_1h = aggregate_symbol_tf("TEST", "1h", source_glob=str(src), out_path=out_1h)
            self.assertEqual(n_1h, 2)
            df_1h = pq.read_table(out_1h).to_pandas()
            self.assertEqual(df_1h["t"].tolist(), [mon_00, mon_00 + 3600])
            self.assertEqual(df_1h["o"].tolist(), [100.0, 102.5])
            self.assertEqual(df_1h["h"].tolist(), [105.0, 103.0])
            self.assertEqual(df_1h["l"].tolist(), [98.0, 102.0])
            self.assertEqual(df_1h["c"].tolist(), [102.5, 102.8])
            self.assertEqual(df_1h["bar_count"].tolist(), [3, 1])
            self.assertEqual(df_1h["is_complete"].tolist(), [False, False])

            n_1w = aggregate_symbol_tf("TEST", "1w", source_glob=str(src), out_path=out_1w)
            self.assertEqual(n_1w, 1)
            df_1w = pq.read_table(out_1w).to_pandas()
            self.assertEqual(df_1w["t"].tolist(), [mon_00])  # Monday 00:00 UTC

    def test_dukascopy_bi5_parse_mid_spread_and_ny17_roll(self):
        import lzma
        from datetime import datetime, timezone

        day_ts = int(datetime(2024, 1, 2, 0, 0, 0, tzinfo=timezone.utc).timestamp())
        bid_raw = lzma.compress(RECORD_STRUCT.pack(60, 110000, 110050, 109980, 110080, 12.5))
        ask_raw = lzma.compress(RECORD_STRUCT.pack(60, 110020, 110070, 110000, 110100, 10.5))

        bid_map = parse_bi5_candles(bid_raw, day_ts, 1e-5)
        ask_map = parse_bi5_candles(ask_raw, day_ts, 1e-5)
        tbl = merge_bid_ask_mid(bid_map, ask_map)
        self.assertEqual(tbl.num_rows, 1)
        self.assertEqual(tbl.column("t").to_pylist(), [day_ts + 60])
        self.assertAlmostEqual(tbl.column("o").to_pylist()[0], 1.1001, places=6)
        self.assertAlmostEqual(tbl.column("spread_avg").to_pylist()[0], 0.0002, places=6)

        # 2024-01-02 21:59 UTC == 16:59 EST -> belongs to Jan 1 17:00 EST (22:00 UTC)
        # 2024-01-02 22:01 UTC == 17:01 EST -> belongs to Jan 2 17:00 EST (22:00 UTC)
        t_before = int(datetime(2024, 1, 2, 21, 59, 0, tzinfo=timezone.utc).timestamp())
        t_after = int(datetime(2024, 1, 2, 22, 1, 0, tzinfo=timezone.utc).timestamp())
        self.assertEqual(
            fx_trading_day_start_utc(t_before),
            int(datetime(2024, 1, 1, 22, 0, 0, tzinfo=timezone.utc).timestamp()),
        )
        self.assertEqual(
            fx_trading_day_start_utc(t_after),
            int(datetime(2024, 1, 2, 22, 0, 0, tzinfo=timezone.utc).timestamp()),
        )

    def test_alpaca_rth_filter_and_us_aggregation(self):
        # 2024-01-02 (Tue): 09:29 NY = 14:29 UTC (premarket), 09:30 NY = 14:30 UTC (RTH)
        sample = [
            {"t": "2024-01-02T14:29:00Z", "o": 470.0, "h": 470.5, "l": 469.5, "c": 470.2, "v": 100, "vw": 470.1, "n": 3},
            {"t": "2024-01-02T14:30:00Z", "o": 472.0, "h": 472.8, "l": 471.9, "c": 472.5, "v": 500, "vw": 472.4, "n": 20},
            {"t": "2024-01-02T14:31:00Z", "o": 472.5, "h": 473.0, "l": 472.2, "c": 472.9, "v": 400, "vw": 472.7, "n": 15},
            {"t": "2024-01-02T21:00:00Z", "o": 473.0, "h": 473.1, "l": 472.8, "c": 472.9, "v": 50, "vw": 472.9, "n": 2},
        ]
        tbl = parse_alpaca_bars(sample)
        self.assertEqual(tbl.num_rows, 4)
        self.assertEqual(tbl.column("is_rth").to_pylist(), [False, True, True, False])
        self.assertFalse(is_us_rth(tbl.column("t").to_pylist()[0]))
        self.assertTrue(is_us_rth(tbl.column("t").to_pylist()[1]))

        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "1m.parquet"
            pq.write_table(tbl, src)
            cnts = aggregate_us_timeframes(
                "SPY", tfs=["1h", "1d"], rth_only=True, source_glob=str(src), out_root=Path(td)
            )
            self.assertEqual(cnts, {"1h": 1, "1d": 1})
            df_1d = pq.read_table(Path(td) / "us_1d" / "SPY" / "data.parquet").to_pandas()
            self.assertAlmostEqual(df_1d["o"].tolist()[0], 472.0)
            self.assertAlmostEqual(df_1d["c"].tolist()[0], 472.9)
            self.assertEqual(df_1d["bar_count"].tolist()[0], 2)


if __name__ == "__main__":
    unittest.main()
