"""Run outside the checkout with a non-editable wheel installed."""
from pathlib import Path

import akshare
from fastapi.testclient import TestClient

import src.worker
from web import server

root = Path(__file__).resolve().parents[1]
for module in (src.worker, server):
    if Path(module.__file__).resolve().is_relative_to(root / module.__name__.split(".")[0]):
        raise RuntimeError("Imports resolved to checkout rather than wheel")
assert callable(akshare.stock_financial_abstract_ths)
with TestClient(server.app) as client:
    for path in ("/", "/login", "/js/app.js", "/js/login.js", "/css/app.css"):
        response = client.get(path)
        assert response.status_code == 200 and response.content, path
print("PASS: wheel imports and dashboard assets")
