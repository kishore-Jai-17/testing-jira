# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""Landed Cost Voucher: how charges are distributed, which inputs are refused, and what cancel undoes."""

import re

import frappe
from frappe.utils import flt

from erpnext.accounts.doctype.account.test_account import get_inventory_account
from erpnext.stock.doctype.landed_cost_voucher.test_landed_cost_voucher import (
	get_expense_account,
	make_landed_cost_voucher,
)
from erpnext.stock.doctype.purchase_receipt.test_purchase_receipt import (
	get_gl_entries,
	make_purchase_receipt,
)
from erpnext.tests.utils import ERPNextTestSuite

PERPETUAL_COMPANY = "_Test Company with perpetual inventory"
PERPETUAL_WAREHOUSE = "Stores - TCP1"

MISMATCH_MESSAGE = (
	"Total Applicable Charges in Purchase Receipt Items table must be same as Total Taxes and Charges"
)


def make_receipt(rows, **kwargs):
	"""Submit a Purchase Receipt of `_Test Item` with one row per (qty, rate) pair."""
	first_qty, first_rate = rows[0]
	receipt = make_purchase_receipt(qty=first_qty, rate=first_rate, do_not_save=True, **kwargs)
	template = receipt.items[0]

	for qty, rate in rows[1:]:
		receipt.append(
			"items",
			{
				"item_code": template.item_code,
				"warehouse": template.warehouse,
				"qty": qty,
				"received_qty": qty,
				"stock_qty": qty,
				"rate": rate,
				"conversion_factor": 1.0,
				"stock_uom": template.stock_uom,
				"uom": template.uom,
				"cost_center": template.cost_center,
			},
		)

	receipt.insert()
	receipt.submit()
	return receipt


def make_voucher(receipt, charges, basis, **kwargs):
	"""An unsaved voucher against `receipt` with its rows loaded from the receipt."""
	voucher = make_landed_cost_voucher(
		company=receipt.company,
		receipt_document_type=receipt.doctype,
		receipt_document=receipt.name,
		charges=charges,
		distribute_charges_based_on=basis,
		do_not_save=True,
		**kwargs,
	)
	voucher.get_items_from_purchase_receipts()
	return voucher


def message_pattern(message):
	return re.escape(message)


class TestComplexLandedCost(ERPNextTestSuite):
	def make_uneven_receipt(self):
		# Quantities 1, 3, 3 and amounts 20, 60, 90: the total qty (7) and the total amount (170)
		# both leave a rounding remainder when 100 is shared out, in opposite directions.
		return make_receipt([(1, 20), (3, 20), (3, 30)])

	def test_qty_basis_splits_by_qty_and_last_row_absorbs_the_remainder(self):
		receipt = self.make_uneven_receipt()
		voucher = make_voucher(receipt, charges=100, basis="Qty")
		voucher.insert()

		self.assertEqual([row.qty for row in voucher.items], [1, 3, 3])
		# 100 / 7 per unit: 14.29 + 42.86 + 42.86 is 100.01, so the last row gives back 0.01.
		self.assertEqual([row.applicable_charges for row in voucher.items], [14.29, 42.86, 42.85])
		self.assertEqual(
			flt(sum(row.applicable_charges for row in voucher.items), 2), voucher.total_taxes_and_charges
		)
		self.assertEqual(voucher.total_taxes_and_charges, 100)

	def test_amount_basis_splits_by_amount_on_the_same_receipt(self):
		receipt = self.make_uneven_receipt()

		by_qty = make_voucher(receipt, charges=100, basis="Qty")
		by_qty.insert()
		by_amount = make_voucher(receipt, charges=100, basis="Amount")
		by_amount.insert()

		self.assertEqual([row.amount for row in by_amount.items], [20, 60, 90])
		# 100 / 170 per unit of amount: 11.76 + 35.29 + 52.94 is 99.99, so the last row takes 0.01 more.
		self.assertEqual([row.applicable_charges for row in by_amount.items], [11.76, 35.29, 52.95])
		self.assertEqual(
			flt(sum(row.applicable_charges for row in by_amount.items), 2),
			by_amount.total_taxes_and_charges,
		)
		self.assertNotEqual(
			[row.applicable_charges for row in by_amount.items],
			[row.applicable_charges for row in by_qty.items],
		)

	def test_amount_basis_refuses_a_receipt_whose_amount_is_zero(self):
		receipt = make_purchase_receipt(qty=5, rate=0, do_not_save=True)
		receipt.items[0].allow_zero_valuation_rate = 1
		receipt.insert()
		receipt.submit()

		voucher = make_voucher(receipt, charges=80, basis="Amount")

		with self.assertRaisesRegex(
			frappe.ValidationError,
			message_pattern("Total Amount of all items is zero. Set 'Distribute Charges Based On' to Qty."),
		):
			voucher.insert()

		# The advice in the message works: the same voucher distributes by Qty.
		voucher.distribute_charges_based_on = "Qty"
		voucher.insert()
		self.assertEqual([row.applicable_charges for row in voucher.items], [80])

	def test_qty_basis_refuses_rows_whose_qty_is_zero(self):
		# A submitted receipt cannot hold qty 0 rows, so the voucher is built by hand and the
		# distribution step that raises the error is called directly.
		voucher = frappe.new_doc("Landed Cost Voucher")
		voucher.company = "_Test Company"
		voucher.distribute_charges_based_on = "Qty"
		for amount in (100, 200):
			voucher.append("items", {"item_code": "_Test Item", "qty": 0, "amount": amount})
		voucher.append("taxes", {"amount": 80})
		voucher.total_taxes_and_charges = 80

		with self.assertRaisesRegex(
			frappe.ValidationError,
			message_pattern("Total Qty of all items is zero. Set 'Distribute Charges Based On' to Amount."),
		):
			voucher.set_applicable_charges_on_item()

	def test_manual_distribution_refuses_charges_that_do_not_add_up_on_submit(self):
		receipt = make_receipt([(10, 100), (5, 100)])
		voucher = make_voucher(receipt, charges=100, basis="Distribute Manually")
		voucher.items[0].applicable_charges = 60
		voucher.items[1].applicable_charges = 30

		# Saving does not compare the rows with the total; submitting does.
		voucher.insert()
		with self.assertRaisesRegex(frappe.ValidationError, message_pattern(MISMATCH_MESSAGE)):
			voucher.submit()

		# The check runs in on_submit, before the receipt is touched.
		self.assertEqual(
			frappe.db.get_value("Purchase Receipt Item", receipt.items[0].name, "landed_cost_voucher_amount"),
			0,
		)

	def test_manual_distribution_tolerates_less_than_two_units_of_the_last_digit(self):
		receipt = make_receipt([(10, 100), (5, 100)])
		precision = frappe.get_precision("Landed Cost Item", "applicable_charges")
		unit = 1 / 10**precision

		# One unit short: accepted, and the rounding remainder lands on the last row.
		accepted = make_voucher(receipt, charges=100, basis="Distribute Manually")
		accepted.items[0].applicable_charges = 60
		accepted.items[1].applicable_charges = flt(40 - unit, precision)
		accepted.insert()
		accepted.submit()

		self.assertEqual([row.applicable_charges for row in accepted.items], [60, 40])

	def test_manual_distribution_refuses_two_units_of_the_last_digit(self):
		receipt = make_receipt([(10, 100), (5, 100)])
		precision = frappe.get_precision("Landed Cost Item", "applicable_charges")
		unit = 1 / 10**precision

		# Two units short is the first difference that is refused.
		refused = make_voucher(receipt, charges=100, basis="Distribute Manually")
		refused.items[0].applicable_charges = 60
		refused.items[1].applicable_charges = flt(40 - 2 * unit, precision)
		refused.insert()
		with self.assertRaisesRegex(frappe.ValidationError, message_pattern(MISMATCH_MESSAGE)):
			refused.submit()

	def test_manual_distribution_refuses_a_negative_row_with_its_row_number(self):
		receipt = make_receipt([(10, 100), (5, 100)])
		voucher = make_voucher(receipt, charges=100, basis="Distribute Manually")
		# The rows add up to the total, so only the sign of a row is wrong.
		voucher.items[0].applicable_charges = 110
		voucher.items[1].applicable_charges = -10
		voucher.insert()

		with self.assertRaisesRegex(
			frappe.ValidationError,
			r"Row 2: Applicable Charges for Item .*_Test Item.* cannot be negative",
		):
			voucher.submit()

	def test_manual_distribution_with_all_charges_zero_gets_its_own_message(self):
		# Not the Qty/Amount message: the manual basis has no item total to switch away from.
		receipt = make_receipt([(10, 100), (5, 100)])
		voucher = make_voucher(receipt, charges=100, basis="Distribute Manually")
		voucher.insert()

		with self.assertRaisesRegex(
			frappe.ValidationError,
			message_pattern(
				"Total distribute manually for all items is zero, maybe you should change "
				"'Distribute Charges Based On'"
			),
		):
			voucher.submit()

	def get_stock_value_difference(self, receipt):
		differences = frappe.get_all(
			"Stock Ledger Entry",
			filters={"voucher_type": receipt.doctype, "voucher_no": receipt.name, "is_cancelled": 0},
			pluck="stock_value_difference",
		)
		return flt(sum(differences), 2)

	def get_receipt_gl_balances(self, receipt):
		balances = {}
		for entry in get_gl_entries(receipt.doctype, receipt.name, skip_cancelled=True):
			balances[entry.account] = flt(
				balances.get(entry.account, 0) + flt(entry.debit) - flt(entry.credit), 2
			)
		return balances

	def test_cancelling_the_voucher_restores_valuation_and_reposts_the_ledgers(self):
		receipt = make_receipt(
			[(10, 100)],
			company=PERPETUAL_COMPANY,
			warehouse=PERPETUAL_WAREHOUSE,
			supplier_warehouse=PERPETUAL_WAREHOUSE,
		)
		stock_account = get_inventory_account(PERPETUAL_COMPANY, PERPETUAL_WAREHOUSE)
		charges_account = get_expense_account(PERPETUAL_COMPANY)

		voucher = make_landed_cost_voucher(
			company=PERPETUAL_COMPANY,
			receipt_document_type=receipt.doctype,
			receipt_document=receipt.name,
			charges=100,
		)

		receipt.reload()
		self.assertEqual(receipt.items[0].landed_cost_voucher_amount, 100)
		self.assertEqual(receipt.items[0].valuation_rate, 110)
		self.assertEqual(self.get_stock_value_difference(receipt), 1100)
		balances = self.get_receipt_gl_balances(receipt)
		self.assertEqual(balances[stock_account], 1100)
		self.assertEqual(balances[charges_account], -100)

		voucher.cancel()

		receipt.reload()
		self.assertEqual(receipt.items[0].landed_cost_voucher_amount, 0)
		self.assertEqual(receipt.items[0].valuation_rate, 100)
		self.assertEqual(self.get_stock_value_difference(receipt), 1000)
		balances = self.get_receipt_gl_balances(receipt)
		self.assertEqual(balances[stock_account], 1000)
		self.assertEqual(balances.get(charges_account, 0), 0)
