"""Optional online probe. Only the public THS summary table is requested."""
import json
import signal
import time
from datetime import datetime
from unittest.mock import patch

from src.data_fetcher import akshare_fetcher as fetcher


def timeout(*args):
    raise TimeoutError()


def probe(code):
    row = dict(code=code, at=datetime.now().astimezone().isoformat())
    t = time.monotonic()
    try:
        signal.alarm(12)
        table = fetcher.ak.stock_financial_abstract_ths(symbol=code, indicator="按报告期")
        signal.alarm(0)
        with patch.object(fetcher, "_cached_fetch", side_effect=[table, None, table]):
            c = fetcher._fetch_core_fields(code, "2024")
            history = fetcher._fetch_historical(code)[0]
        row.update(revenue_total=c.revenue, profit=c.net_profit,
                   history_years=[i["year"] for i in history])
    except Exception as e:
        row["error"] = type(e).__name__
    finally:
        signal.alarm(0)
    row["seconds"] = round(time.monotonic()-t,3)
    return row


if __name__ == "__main__":
    signal.signal(signal.SIGALRM,timeout)
    for symbol in ("600519","000651","600690"):
        print(json.dumps(probe(symbol)))
        time.sleep(.5)
