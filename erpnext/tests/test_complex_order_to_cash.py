# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""Order to cash: one chain through delivery, billing, over-delivery limit, advance payment and return.

Each test builds its own Sales Order, so the tests do not depend on each other. The suite rolls back
after every test (`ERPNextTestSuite.tearDown`), so nothing here commits or cleans up.
"""

import frappe
from frappe.utils import flt

from erpnext.accounts.doctype.payment_entry.payment_entry import get_payment_entry
from erpnext.accounts.doctype.sales_invoice.test_sales_invoice import create_sales_invoice
from erpnext.controllers.sales_and_purchase_return import make_return_doc
from erpnext.controllers.status_updater import OverAllowanceError
from erpnext.selling.doctype.sales_order.mapper import make_delivery_note, make_sales_invoice
from erpnext.selling.doctype.sales_order.test_sales_order import make_sales_order
from erpnext.stock.doctype.item.test_item import make_item
from erpnext.stock.doctype.stock_entry.stock_entry_utils import make_stock_entry
from erpnext.tests.assertions import assert_raises_with_savepoint
from erpnext.tests.utils import ERPNextTestSuite

WAREHOUSE = "_Test Warehouse - _TC"
ORDERED_QTY = 10
RATE = 100
OVER_DELIVERY_ROLE = "Stock Manager"
ROLE_USER = "test@example.com"


class TestComplexOrderToCash(ERPNextTestSuite):
	def setUp(self):
		# a stock item of its own, so that no allowance set on a shared test item can leak in
		self.item = make_item(properties={"is_stock_item": 1}).name
		self.assertFalse(frappe.db.get_value("Item", self.item, "over_delivery_receipt_allowance"))
		make_stock_entry(item_code=self.item, target=WAREHOUSE, qty=50, rate=RATE)

	def make_order(self, qty=ORDERED_QTY):
		return make_sales_order(item_code=self.item, qty=qty, rate=RATE, warehouse=WAREHOUSE)

	def make_delivery(self, order, qty=None):
		dn = make_delivery_note(order.name)
		if qty is not None:
			dn.items[0].qty = qty
		dn.insert()
		return dn

	def make_invoice(self, order, qty):
		si = make_sales_invoice(order.name)
		si.items[0].qty = qty
		si.insert()
		si.submit()
		return si

	def get_order_status(self, order):
		return frappe.db.get_value(
			"Sales Order", order.name, ["status", "per_delivered", "per_billed"], as_dict=True
		)

	def test_status_follows_delivery_and_billing(self):
		so = self.make_order()
		self.assertEqual(self.get_order_status(so).status, "To Deliver and Bill")

		# partial delivery and partial billing: both are under 100%
		self.make_delivery(so, qty=4).submit()
		self.make_invoice(so, qty=3)

		state = self.get_order_status(so)
		self.assertEqual(flt(state.per_delivered), 40)
		self.assertEqual(flt(state.per_billed), 30)
		self.assertEqual(state.status, "To Deliver and Bill")

		# the rest is delivered, billing is still under 100%
		self.make_delivery(so).submit()

		state = self.get_order_status(so)
		self.assertEqual(flt(state.per_delivered), 100)
		self.assertEqual(flt(state.per_billed), 30)
		self.assertEqual(state.status, "To Bill")

	def test_over_delivery_is_refused_without_allowance(self):
		so = self.make_order()
		# the allowed role is set, but the user does not hold it, and there is no percentage allowance
		self.assertNotIn(OVER_DELIVERY_ROLE, frappe.get_roles(ROLE_USER))

		with self.change_settings(
			"Stock Settings",
			{
				"over_delivery_receipt_allowance": None,
				"role_allowed_to_over_deliver_receive": OVER_DELIVERY_ROLE,
			},
		):
			dn = self.make_delivery(so, qty=ORDERED_QTY + 5)
			frappe.clear_messages()

			# the savepoint undoes the partial writes made before the check throws
			with self.set_user(ROLE_USER), assert_raises_with_savepoint(self, OverAllowanceError) as raised:
				dn.flags.ignore_permissions = True
				dn.submit()

		self.assertTrue(str(raised.exception).startswith("This document is over limit by"))
		self.assertTrue(any(log.get("title") == "Limit Crossed" for log in frappe.get_message_log()))
		self.assertEqual(flt(frappe.db.get_value("Sales Order", so.name, "per_delivered")), 0)

	def test_delivery_of_exactly_the_ordered_qty_is_accepted(self):
		so = self.make_order()

		with self.change_settings(
			"Stock Settings",
			{"over_delivery_receipt_allowance": None, "role_allowed_to_over_deliver_receive": None},
		):
			self.make_delivery(so, qty=ORDERED_QTY).submit()

		state = self.get_order_status(so)
		self.assertEqual(flt(state.per_delivered), 100)
		self.assertEqual(state.status, "To Bill")

	def test_over_delivery_is_allowed_for_the_role_with_a_warning(self):
		so = self.make_order()
		frappe.get_doc("User", ROLE_USER).add_roles(OVER_DELIVERY_ROLE)
		# the roles are cached outside the transaction: drop the entry now and again after the rollback
		frappe.cache.hdel("roles", ROLE_USER)
		self.addCleanup(frappe.cache.hdel, "roles", ROLE_USER)

		with self.change_settings(
			"Stock Settings",
			{
				"over_delivery_receipt_allowance": None,
				"role_allowed_to_over_deliver_receive": OVER_DELIVERY_ROLE,
			},
		):
			dn = self.make_delivery(so, qty=ORDERED_QTY + 5)
			frappe.clear_messages()

			with self.set_user(ROLE_USER):
				dn.flags.ignore_permissions = True
				dn.submit()

		self.assertEqual(dn.docstatus, 1)
		warnings = [
			log["message"] for log in frappe.get_message_log() if "ignored for item" in log["message"]
		]
		self.assertTrue(warnings)
		self.assertIn(self.item, warnings[0])
		self.assertIn(OVER_DELIVERY_ROLE, warnings[0])

	def test_advance_payment_against_sales_order(self):
		so = self.make_order()
		advance = 600

		pe = get_payment_entry("Sales Order", so.name, party_amount=advance, bank_account="_Test Cash - _TC")
		pe.paid_from = "Debtors - _TC"
		pe.insert()
		pe.submit()

		self.assertEqual(pe.paid_amount, advance)
		self.assertEqual(frappe.db.get_value("Sales Order", so.name, "advance_paid"), advance)

	def make_unpaid_invoice(self):
		invoice = create_sales_invoice(item_code=self.item, qty=2, rate=100)
		invoice.reload()
		self.assertEqual(invoice.status, "Unpaid")
		self.assertEqual(invoice.outstanding_amount, invoice.grand_total)
		return invoice

	def test_full_return_marks_the_invoice_as_credit_note_issued(self):
		invoice = self.make_unpaid_invoice()

		# `Update Outstanding for Self` is checked by default (sales_invoice.json); clear it so that the
		# return is settled against the original invoice
		return_invoice = make_return_doc(invoice.doctype, invoice.name)
		return_invoice.update_outstanding_for_self = 0
		return_invoice.insert()
		return_invoice.submit()

		invoice.reload()
		self.assertEqual(return_invoice.grand_total, -invoice.grand_total)
		self.assertEqual(return_invoice.outstanding_amount, 0)
		self.assertEqual(invoice.status, "Credit Note Issued")
		self.assertEqual(flt(invoice.outstanding_amount), 0)

	def test_return_with_default_settings_keeps_the_original_invoice_open(self):
		invoice = self.make_unpaid_invoice()

		# confirmed on first run: the field defaults to 1, so the return carries its own outstanding
		return_invoice = make_return_doc(invoice.doctype, invoice.name)
		self.assertEqual(return_invoice.update_outstanding_for_self, 1)
		return_invoice.insert()
		return_invoice.submit()

		invoice.reload()
		self.assertEqual(return_invoice.outstanding_amount, -invoice.grand_total)
		self.assertEqual(invoice.status, "Unpaid")
		self.assertEqual(invoice.outstanding_amount, invoice.grand_total)
