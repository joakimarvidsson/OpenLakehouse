"""OpenLakehouse Python SDK.

from openlakehouse_sdk import Client
olh = Client("http://127.0.0.1:8080", username="admin", password="...")
rows = olh.sql("SELECT * FROM lakehouse.gld_markets.fct_daily_features LIMIT 5")
run = olh.run_pipeline("markets_medallion", wait=True)
"""

from .client import ApiError, Client, QueryResult

__all__ = ["ApiError", "Client", "QueryResult"]
__version__ = "1.17.0"
