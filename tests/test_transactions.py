"""Check real sale accounting, retries and atomic holding changes using temporary SQLite files."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime
from decimal import Decimal
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
import uuid
from zoneinfo import ZoneInfoNotFoundError

from portfolio import PortfolioError, add_position, list_positions, update_goal
from transactions import list_sales, open_sales, record_sale


TODAY = "2026-12-14"
NOW = datetime.fromisoformat("2026-12-14T12:00:00+00:00").timestamp()


def sale(**changes):
    return {"requestId": str(uuid.uuid4()), "symbol": "AAPL", "quantity": "2", "price": "120",
            "fees": "1", "soldAt": TODAY, **changes}


class SaleTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.database = Path(self.directory.name) / "portfolio.sqlite3"
        self.clock = patch("transactions.time.time", return_value=NOW)
        self.clock.start()
        self.addCleanup(self.clock.stop)
        self.add()

    def add(self, symbol="AAPL", quantity="10", average_price="100", currency="CHF"):
        return add_position({"symbol": symbol, "quantity": quantity, "averagePrice": average_price, "currency": currency},
                            {"symbol": symbol, "name": "Company " + symbol, "exchange": "NASDAQ", "instrumentType": "EQUITY"},
                            self.database)

    def test_partial_sale_stores_profit_fees_and_remaining_purchase_data(self):
        update_goal("AAPL", "Hold for years", self.database)
        result = record_sale(sale(), self.database)
        transaction, position = result["sale"], result["position"]
        self.assertEqual(transaction["currency"], "CHF")
        self.assertEqual(transaction["allocatedCost"], "200")
        self.assertEqual(transaction["grossProceeds"], "240")
        self.assertEqual(transaction["netProceeds"], "239")
        self.assertEqual(transaction["realizedProfit"], "39")
        self.assertEqual(transaction["realizedPercent"], "19.5")
        self.assertEqual(transaction["remainingQuantity"], "8")
        self.assertEqual(position["quantity"], "8")
        self.assertEqual(position["costBasis"], "800")
        self.assertEqual(position["averagePrice"], "100")
        self.assertEqual(position["investmentGoal"], "Hold for years")
        self.assertEqual(position["goalVersion"], 1)
        self.assertEqual(list_sales(self.database), [transaction])

    def test_loss_and_fee_larger_than_proceeds_are_retained(self):
        first = record_sale(sale(quantity="1", price="80", fees="2"), self.database)["sale"]
        self.assertEqual(first["realizedProfit"], "-22")
        self.assertEqual(first["realizedPercent"], "-22")
        second = record_sale(sale(quantity="1", price="0", fees="3"), self.database)["sale"]
        self.assertEqual(second["netProceeds"], "-3")
        self.assertEqual(second["realizedProfit"], "-103")
        self.assertEqual(second["realizedPercent"], "-103")

    def test_full_sale_removes_holding_but_preserves_original_history_after_rebuy(self):
        result = record_sale(sale(quantity="10", price="110", fees="2"), self.database)
        self.assertIsNone(result["position"])
        self.assertEqual(list_positions(self.database), [])
        self.assertEqual(result["sale"]["realizedProfit"], "98")
        self.add(quantity="3", average_price="150", currency="USD")
        self.assertEqual(list_sales(self.database), [result["sale"]])
        self.assertEqual(list_sales(self.database)[0]["currency"], "CHF")
        self.assertEqual(list_positions(self.database)[0]["averagePrice"], "150")

    def test_fractional_share_accounting_does_not_use_binary_float(self):
        self.add("SMALL", quantity="0.00000003", average_price="0.00000001", currency="USD")
        transaction = record_sale(sale(symbol="SMALL", quantity="0.00000002", price="0.00000003", fees="0"), self.database)["sale"]
        self.assertEqual(transaction["allocatedCost"], "0.0000000000000002")
        self.assertEqual(transaction["grossProceeds"], "0.0000000000000006")
        self.assertEqual(transaction["realizedProfit"], "0.0000000000000004")
        self.assertEqual(transaction["realizedPercent"], "200")
        self.assertEqual(transaction["remainingQuantity"], "0.00000001")

    def test_largest_supported_inputs_keep_exact_cent_values(self):
        number = "999999999999.99999999"
        self.add("LARGE", quantity=number, average_price=number)
        transaction = record_sale(sale(symbol="LARGE", quantity=number, price="1000000000000", fees="0.01"), self.database)["sale"]
        self.assertEqual(transaction["allocatedCost"], "999999999999999999980000.0000000000000001")
        self.assertEqual(transaction["grossProceeds"], "999999999999999999990000")
        self.assertEqual(transaction["realizedProfit"], "9999.9899999999999999")

    def test_zero_cost_holding_has_no_invented_percentage(self):
        self.add("GIFT", quantity="2", average_price="0")
        transaction = record_sale(sale(symbol="GIFT", quantity="1", price="50", fees="0"), self.database)["sale"]
        self.assertEqual(transaction["realizedProfit"], "50")
        self.assertIsNone(transaction["realizedPercent"])

    def test_repeated_uuid_returns_original_response_without_selling_again(self):
        payload = sale()
        original = record_sale(payload, self.database)
        record_sale(sale(quantity="1"), self.database)
        self.assertEqual(record_sale(payload, self.database), original)
        self.assertEqual(list_positions(self.database)[0]["quantity"], "7")
        self.assertEqual(len(list_sales(self.database)), 2)

    def test_full_sale_retry_still_works_after_position_is_removed(self):
        payload = sale(quantity="10")
        original = record_sale(payload, self.database)
        self.assertEqual(record_sale(payload, self.database), original)
        self.assertEqual(len(list_sales(self.database)), 1)

    def test_semantically_equal_decimal_retry_is_not_a_second_sale(self):
        payload = sale(quantity="2.00", price="120.0", fees="1.00")
        original = record_sale(payload, self.database)
        self.assertEqual(record_sale({**payload, "quantity": "2", "price": "120", "fees": "1"}, self.database), original)

    def test_reused_uuid_with_different_payload_is_rejected(self):
        payload = sale()
        record_sale(payload, self.database)
        with self.assertRaises(PortfolioError) as error:
            record_sale({**payload, "quantity": "1"}, self.database)
        self.assertEqual(error.exception.status, 409)
        self.assertEqual(list_positions(self.database)[0]["quantity"], "8")

    def test_oversell_or_unknown_symbol_changes_nothing(self):
        original = list_positions(self.database)
        for payload, expected in [(sale(quantity="10.00000001"), 409), (sale(symbol="MSFT"), 404)]:
            with self.assertRaises(PortfolioError) as error:
                record_sale(payload, self.database)
            self.assertEqual(error.exception.status, expected)
        self.assertEqual(list_positions(self.database), original)
        self.assertEqual(list_sales(self.database), [])

    def test_invalid_inputs_never_change_a_position(self):
        for field, values in {
            "requestId": [None, "not-a-uuid", 5],
            "quantity": [None, True, 1, "0", "-1", "NaN", "1e2", "1.123456789"],
            "price": [None, True, "-1", "Infinity", "1000000000001"],
            "fees": [None, "-0.01", "1.000000001"],
            "soldAt": [None, "20261214", "2026-02-30", "2026-12-15", "2026-1-1", "2026-12-14T00:00:00"],
        }.items():
            for value in values:
                with self.subTest(field=field, value=value), self.assertRaises(PortfolioError):
                    record_sale(sale(**{field: value}), self.database)
        with self.assertRaises(PortfolioError):
            record_sale({**sale(), "currency": "USD"}, self.database)
        self.assertEqual(list_positions(self.database)[0]["quantity"], "10")
        self.assertEqual(list_sales(self.database), [])

    def test_missing_time_zone_data_rejects_without_changing_holdings(self):
        with patch("transactions.ZoneInfo", side_effect=ZoneInfoNotFoundError("missing")):
            with self.assertRaises(PortfolioError) as error:
                record_sale(sale(), self.database)
        self.assertEqual(error.exception.status, 503)
        self.assertEqual(list_positions(self.database)[0]["quantity"], "10")
        self.assertEqual(list_sales(self.database), [])

    def test_concurrent_sales_cannot_oversell(self):
        def sell(_):
            try:
                return record_sale(sale(quantity="6"), self.database)["sale"]
            except PortfolioError as error:
                return error.status
        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(sell, range(2)))
        self.assertEqual(sum(isinstance(result, dict) for result in results), 1)
        self.assertIn(409, results)
        self.assertEqual(list_positions(self.database)[0]["quantity"], "4")
        self.assertEqual(len(list_sales(self.database)), 1)

    def test_concurrent_duplicate_sale_executes_once(self):
        payload = sale()
        with ThreadPoolExecutor(max_workers=4) as executor:
            results = list(executor.map(lambda _: record_sale(payload, self.database), range(4)))
        self.assertTrue(all(result == results[0] for result in results))
        self.assertEqual(list_positions(self.database)[0]["quantity"], "8")
        self.assertEqual(len(list_sales(self.database)), 1)

    def test_history_insertion_failure_rolls_back_the_holding_change(self):
        with closing(open_sales(self.database)) as connection, connection:
            connection.execute("CREATE TRIGGER reject_test_sale BEFORE INSERT ON sales BEGIN SELECT RAISE(ABORT, 'test rejection'); END")
        with self.assertRaises(sqlite3.IntegrityError):
            record_sale(sale(), self.database)
        self.assertEqual(list_positions(self.database)[0]["quantity"], "10")
        self.assertEqual(list_sales(self.database), [])

    def test_history_uses_trade_date_order_and_preserves_every_snapshot(self):
        older = record_sale(sale(soldAt="2026-12-01"), self.database)["sale"]
        newer = record_sale(sale(soldAt="2026-12-10"), self.database)["sale"]
        oldest = record_sale(sale(soldAt="2026-11-20"), self.database)["sale"]
        self.assertEqual(list_sales(self.database), [newer, older, oldest])
        self.assertEqual(sum(Decimal(item["realizedProfit"]) for item in list_sales(self.database)), Decimal("117"))


if __name__ == "__main__":
    unittest.main()
