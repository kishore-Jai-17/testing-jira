# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
# See license.txt

import frappe
from frappe.utils import flt

from erpnext.controllers.sales_and_purchase_return import StockOverReturnError
from erpnext.selling.doctype.return_authorization.mapper import make_return_delivery_note
from erpnext.selling.doctype.return_authorization.return_authorization import (
	ReturnAuthorizationQtyError,
	ReturnAuthorizationStatusError,
)
from erpnext.stock.doctype.delivery_note.mapper import make_sales_return
from erpnext.stock.doctype.delivery_note.test_delivery_note import create_delivery_note
from erpnext.stock.doctype.item.test_item import make_item
from erpnext.stock.doctype.stock_entry.stock_entry_utils import make_stock_entry
from erpnext.tests.utils import ERPNextTestSuite

TEST_ITEM = "_Test Item"
TEST_ITEM_2 = "_Test Item Home Desktop 100"
WAREHOUSE = "_Test Warehouse - _TC"


class TestReturnAuthorization(ERPNextTestSuite):
	def make_delivery_note(self, qty=10, items=None):
		"""A submitted Delivery Note of one row (`qty`) or of several rows (`items`: [(item, qty)])."""
		items = items or [(TEST_ITEM, qty)]
		for item_code, item_qty in items:
			make_stock_entry(item_code=item_code, target=WAREHOUSE, qty=item_qty, basic_rate=100)

		dn = create_delivery_note(item_code=items[0][0], qty=items[0][1], do_not_submit=True)
		for item_code, item_qty in items[1:]:
			dn.append(
				"items",
				{
					"item_code": item_code,
					"warehouse": WAREHOUSE,
					"qty": item_qty,
					"rate": 100,
					"conversion_factor": 1,
					"allow_zero_valuation_rate": 1,
					"expense_account": "Cost of Goods Sold - _TC",
					"cost_center": "_Test Cost Center - _TC",
				},
			)
		dn.save()
		dn.submit()
		dn.reload()
		return dn

	def make_authorization(self, dn, quantities, submit=False, approved=None, condition="Used"):
		"""`quantities`: requested qty per Delivery Note row, in row order."""
		doc = frappe.new_doc("Return Authorization")
		doc.naming_series = "RMA-.YYYY.-"
		doc.delivery_note = dn.name
		doc.reason = "Customer changed their mind"
		for row, qty in zip(dn.items, quantities, strict=False):
			doc.append(
				"items",
				{
					"dn_detail": row.name,
					"item_code": row.item_code,
					"requested_qty": qty,
					"condition": condition,
				},
			)
		doc.insert()
		if submit:
			for row, qty in zip(doc.items, approved if approved is not None else quantities, strict=False):
				row.approved_qty = qty
			doc.submit()
		return doc

	def make_return(self, authorization, qty=None):
		"""A draft return Delivery Note from the mapper, with `qty` (positive) on its first row if given."""
		ret = make_return_delivery_note(authorization.name)
		if qty is not None:
			ret.items[0].qty = -qty
		ret.insert()
		return ret

	def make_manager(self, email="rma-manager@example.com", roles=("Sales Manager", "Stock User")):
		return self.make_user(email, roles)

	def make_user(self, email, roles):
		user = frappe.db.exists("User", email) and frappe.get_doc("User", email)
		if not user:
			user = frappe.get_doc(
				{
					"doctype": "User",
					"email": email,
					"first_name": email.split("@")[0],
					"send_welcome_email": 0,
				}
			).insert(ignore_permissions=True)
		user.add_roles(*roles)
		return user.name

	# AC-1, AC-2

	def test_request_at_cap_saves_draft(self):
		dn = self.make_delivery_note(10)
		doc = self.make_authorization(dn, [10])

		self.assertEqual(doc.status, "Draft")
		self.assertEqual(doc.docstatus, 0)
		self.assertEqual(doc.items[0].delivered_qty, 10)
		self.assertEqual(doc.items[0].requested_qty, 10)
		self.assertEqual(doc.customer, dn.customer)

	def test_request_at_remaining_cap_after_prior_authorization(self):
		dn = self.make_delivery_note(10)
		self.make_authorization(dn, [4])

		doc = self.make_authorization(dn, [6])
		self.assertEqual(doc.items[0].requested_qty, 6)

		with self.assertRaises(ReturnAuthorizationQtyError):
			self.make_authorization(dn, [1])

	def test_request_counts_direct_returns(self):
		dn = self.make_delivery_note(10)
		direct = make_sales_return(dn.name)
		direct.items[0].qty = -4
		direct.insert()
		direct.submit()

		self.make_authorization(dn, [6])
		with self.assertRaises(ReturnAuthorizationQtyError):
			self.make_authorization(dn, [7])

	def test_request_above_cap_refused(self):
		dn = self.make_delivery_note(10)
		self.make_authorization(dn, [4])

		with self.assertRaisesRegex(
			ReturnAuthorizationQtyError, "Requested qty 7.0 exceeds the returnable qty 6.0"
		):
			self.make_authorization(dn, [7])

		self.assertEqual(frappe.db.count("Return Authorization", {"delivery_note": dn.name}), 1)

	def test_request_zero_refused(self):
		dn = self.make_delivery_note(10)
		for qty in (0, -1):
			with self.assertRaisesRegex(ReturnAuthorizationQtyError, "greater than 0"):
				self.make_authorization(dn, [qty])

	def test_rejected_and_cancelled_authorizations_free_their_qty(self):
		dn = self.make_delivery_note(10)
		first = self.make_authorization(dn, [10])
		self.make_manager_call(first, "reject")

		self.make_authorization(dn, [10])

	def test_request_for_return_delivery_note_refused(self):
		dn = self.make_delivery_note(10)
		ret = make_sales_return(dn.name)
		ret.insert()
		ret.submit()

		doc = frappe.new_doc("Return Authorization")
		doc.naming_series = "RMA-.YYYY.-"
		doc.delivery_note = ret.name
		doc.reason = "x"
		doc.append("items", {"dn_detail": ret.items[0].name, "item_code": TEST_ITEM, "requested_qty": 1})
		with self.assertRaises(frappe.ValidationError):
			doc.insert()

	# AC-3, AC-4

	def make_manager_call(self, doc, method):
		user = self.make_manager()
		with self.set_user(user):
			doc = frappe.get_doc("Return Authorization", doc.name)
			getattr(doc, method)()
		doc.reload()
		return doc

	def test_approve_at_requested_qty(self):
		dn = self.make_delivery_note(10)
		doc = self.make_authorization(dn, [6])
		doc.items[0].approved_qty = 6
		doc.save()

		user = self.make_manager()
		with self.set_user(user):
			doc = frappe.get_doc("Return Authorization", doc.name)
			doc.items[0].approved_qty = 6
			doc.approve()

		doc.reload()
		self.assertEqual((doc.docstatus, doc.status), (1, "Approved"))
		self.assertEqual(doc.items[0].approved_qty, 6)

	def test_approve_above_requested_refused(self):
		dn = self.make_delivery_note(10)
		doc = self.make_authorization(dn, [6])

		with self.set_user(self.make_manager()):
			doc = frappe.get_doc("Return Authorization", doc.name)
			doc.items[0].approved_qty = 7
			with self.assertRaisesRegex(ReturnAuthorizationQtyError, "cannot exceed requested qty"):
				doc.approve()

	def test_approve_all_zero_refused(self):
		dn = self.make_delivery_note(10)
		doc = self.make_authorization(dn, [6])

		with self.set_user(self.make_manager()):
			doc = frappe.get_doc("Return Authorization", doc.name)
			doc.items[0].approved_qty = 0
			with self.assertRaisesRegex(ReturnAuthorizationQtyError, "Approve at least one row"):
				doc.approve()

	def test_reject_keeps_draft_and_sets_rejected(self):
		dn = self.make_delivery_note(10)
		doc = self.make_authorization(dn, [6])

		doc = self.make_manager_call(doc, "reject")
		self.assertEqual((doc.docstatus, doc.status), (0, "Rejected"))

		doc.reason = "changed"
		with self.assertRaises(ReturnAuthorizationStatusError):
			doc.save()

	def test_reject_works_after_the_qty_was_used_by_a_direct_return(self):
		dn = self.make_delivery_note(10)
		doc = self.make_authorization(dn, [10])
		make_sales_return(dn.name).submit()

		doc = self.make_manager_call(doc, "reject")
		self.assertEqual((doc.docstatus, doc.status), (0, "Rejected"))

	def test_status_rejected_cannot_be_set_by_a_plain_save(self):
		dn = self.make_delivery_note(10)
		doc = self.make_authorization(dn, [6])
		user = self.make_user("rma-sales-user@example.com", ["Sales User"])

		with self.set_user(user):
			doc = frappe.get_doc("Return Authorization", doc.name)
			doc.status = "Rejected"
			doc.save()

		self.assertEqual(frappe.db.get_value("Return Authorization", doc.name, "status"), "Draft")

	# AC-5

	def test_create_return_limited_to_approved_rows(self):
		dn = self.make_delivery_note(items=[(TEST_ITEM, 10), (TEST_ITEM_2, 5)])
		doc = self.make_authorization(dn, [6, 5], submit=True, approved=[6, 0])

		ret = make_return_delivery_note(doc.name)

		self.assertEqual(len(ret.items), 1)
		self.assertEqual(ret.items[0].item_code, TEST_ITEM)
		self.assertEqual(ret.items[0].qty, -6)
		self.assertEqual(ret.items[0].dn_detail, dn.items[0].name)
		self.assertEqual(ret.items[0].return_authorization_item, doc.items[0].name)
		self.assertEqual(
			(ret.is_return, ret.return_against, ret.return_authorization), (1, dn.name, doc.name)
		)
		self.assertEqual((ret.customer, ret.company), (dn.customer, dn.company))

	def test_create_return_builds_only_what_is_still_approved(self):
		dn = self.make_delivery_note(10)
		doc = self.make_authorization(dn, [6], submit=True)
		first = self.make_return(doc, qty=2)
		first.submit()

		ret = make_return_delivery_note(doc.name)
		self.assertEqual(ret.items[0].qty, -4)

	def test_partial_return_of_batch_and_serial_items_gets_the_approved_qty_only(self):
		batch_item = make_item(
			"RMA Batch Item",
			properties={
				"has_batch_no": 1,
				"is_stock_item": 1,
				"create_new_batch": 1,
				"batch_number_series": "RMAB-.#####",
			},
		).name
		serial_item = make_item(
			"RMA Serial Item",
			properties={"has_serial_no": 1, "is_stock_item": 1, "serial_no_series": "RMAS-.#####"},
		).name
		dn = self.make_delivery_note(items=[(batch_item, 5), (serial_item, 5)])
		auth = self.make_authorization(dn, [2, 3], submit=True)

		ret = make_return_delivery_note(auth.name)
		self.assertEqual([row.qty for row in ret.items], [-2, -3])
		ret.insert()
		ret.submit()

		for row, qty in zip(ret.items, (2, 3), strict=True):
			bundle = frappe.get_doc("Serial and Batch Bundle", row.serial_and_batch_bundle)
			self.assertEqual(abs(bundle.total_qty), qty)

		auth.reload()
		self.assertEqual(auth.status, "Completed")

	def test_partial_return_of_a_product_bundle_scales_the_packed_items(self):
		make_stock_entry(item_code=TEST_ITEM, target=WAREHOUSE, qty=50, basic_rate=100)
		make_stock_entry(item_code=TEST_ITEM_2, target=WAREHOUSE, qty=50, basic_rate=100)
		dn = create_delivery_note(item_code="_Test Product Bundle Item", qty=5, warehouse=WAREHOUSE)
		auth = self.make_authorization(dn, [2], submit=True)

		ret = make_return_delivery_note(auth.name)
		ret.insert()
		ret.submit()

		self.assertEqual(ret.items[0].qty, -2)
		delivered = {d.item_code: d.qty for d in dn.packed_items}
		returned = {d.item_code: d.qty for d in ret.packed_items}
		for item_code, qty in delivered.items():
			self.assertEqual(returned[item_code], -qty * 2 / 5)

	# AC-6

	def test_return_above_remaining_approved_refused_on_submit(self):
		dn = self.make_delivery_note(10)
		doc = self.make_authorization(dn, [6], submit=True)
		self.make_return(doc, qty=4).submit()

		over = self.make_return(doc, qty=2)
		over.items[0].qty = -3
		with self.assertRaisesRegex(StockOverReturnError, "exceeds the remaining approved qty 2"):
			over.save()

		self.assertEqual(
			frappe.db.get_value("Return Authorization Item", doc.items[0].name, "returned_qty"), 4
		)

	def test_return_exact_remainder_passes(self):
		dn = self.make_delivery_note(10)
		doc = self.make_authorization(dn, [6], submit=True)
		self.make_return(doc, qty=4).submit()

		ret = self.make_return(doc, qty=2)
		ret.submit()
		self.assertEqual(ret.docstatus, 1)

	def test_return_above_approved_refused_without_the_mapper(self):
		"""The cap holds for a return built by hand or sent through the REST API."""
		dn = self.make_delivery_note(10)
		doc = self.make_authorization(dn, [6], submit=True)

		ret = make_sales_return(dn.name)
		ret.return_authorization = doc.name
		ret.items[0].return_authorization_item = doc.items[0].name
		ret.items[0].qty = -7
		with self.assertRaises(StockOverReturnError):
			ret.insert()

	def test_return_row_not_on_authorization_refused(self):
		dn = self.make_delivery_note(items=[(TEST_ITEM, 10), (TEST_ITEM_2, 5)])
		doc = self.make_authorization(dn, [6, 5], submit=True, approved=[6, 0])

		ret = make_sales_return(dn.name)
		ret.return_authorization = doc.name
		ret.items[0].return_authorization_item = doc.items[0].name
		with self.assertRaisesRegex(frappe.ValidationError, "is not on Return Authorization"):
			ret.insert()

	# AC-7

	def test_create_return_refused_for_non_returnable_status(self):
		dn = self.make_delivery_note(10)

		draft = self.make_authorization(dn, [2])
		rejected = self.make_authorization(dn, [2])
		cancelled = self.make_authorization(dn, [2], submit=True)
		cancelled.cancel()
		self.make_manager_call(rejected, "reject")

		for doc in (draft, rejected, cancelled):
			with self.assertRaises(ReturnAuthorizationStatusError):
				make_return_delivery_note(doc.name)

	def test_linked_return_refused_for_non_returnable_status(self):
		"""A return built by hand against a Draft, Rejected or Cancelled authorization is refused."""
		dn = self.make_delivery_note(10)
		draft = self.make_authorization(dn, [2])
		rejected = self.make_authorization(dn, [2])
		self.make_manager_call(rejected, "reject")
		cancelled = self.make_authorization(dn, [2], submit=True)
		cancelled.cancel()

		for doc in (draft, rejected, cancelled):
			ret = make_sales_return(dn.name)
			ret.return_authorization = doc.name
			ret.items[0].return_authorization_item = doc.items[0].name
			ret.items[0].qty = -1
			# Frappe refuses a link to a cancelled document before the Return Authorization check runs
			with self.assertRaises((ReturnAuthorizationStatusError, frappe.CancelledLinkError)):
				ret.insert()

	# AC-8, AC-9

	def test_status_follows_partial_then_full_return(self):
		dn = self.make_delivery_note(10)
		doc = self.make_authorization(dn, [6], submit=True)

		self.make_return(doc, qty=2).submit()
		self.assert_authorization(doc, "Partly Returned", 2)

		self.make_return(doc, qty=4).submit()
		self.assert_authorization(doc, "Completed", 6)

	def test_cancel_return_steps_status_back(self):
		dn = self.make_delivery_note(10)
		doc = self.make_authorization(dn, [6], submit=True)
		two = self.make_return(doc, qty=2)
		two.submit()
		four = self.make_return(doc, qty=4)
		four.submit()
		self.assert_authorization(doc, "Completed", 6)

		four.cancel()
		self.assert_authorization(doc, "Partly Returned", 2)

		two.cancel()
		self.assert_authorization(doc, "Approved", 0)

	def test_draft_return_does_not_count(self):
		dn = self.make_delivery_note(10)
		doc = self.make_authorization(dn, [6], submit=True)
		self.make_return(doc, qty=6)
		self.assert_authorization(doc, "Approved", 0)

	def test_return_updates_per_returned_on_the_delivery_note(self):
		dn = self.make_delivery_note(10)
		doc = self.make_authorization(dn, [6], submit=True)
		self.make_return(doc, qty=6).submit()

		dn.reload()
		self.assertEqual(dn.items[0].returned_qty, 6)
		self.assertEqual(dn.per_returned, 60)

	def assert_authorization(self, doc, status, returned):
		doc.reload()
		self.assertEqual(doc.status, status)
		self.assertEqual(flt(doc.items[0].returned_qty), returned)
		self.assertGreaterEqual(doc.items[0].returned_qty, 0)

	# AC-10

	def test_cancel_authorization_with_and_without_linked_return(self):
		dn = self.make_delivery_note(10)
		doc = self.make_authorization(dn, [6], submit=True)
		ret = self.make_return(doc, qty=2)
		ret.submit()

		with self.assertRaisesRegex(frappe.ValidationError, "Cancel the linked return Delivery Notes first"):
			doc.cancel()

		ret.cancel()
		doc.reload()
		doc.cancel()
		self.assertEqual((doc.docstatus, doc.status), (2, "Cancelled"))

	def test_cancelled_authorization_frees_qty(self):
		dn = self.make_delivery_note(10)
		doc = self.make_authorization(dn, [10], submit=True)

		with self.assertRaises(ReturnAuthorizationQtyError):
			self.make_authorization(dn, [1])

		doc.cancel()
		self.make_authorization(dn, [10])

	# AC-12

	def test_approve_and_reject_need_approver_role(self):
		dn = self.make_delivery_note(10)
		doc = self.make_authorization(dn, [6])
		doc.items[0].approved_qty = 6
		doc.save()
		user = self.make_user("rma-sales-user@example.com", ["Sales User"])

		with self.set_user(user):
			doc = frappe.get_doc("Return Authorization", doc.name)
			with self.assertRaises(frappe.PermissionError):
				doc.approve()
			with self.assertRaises(frappe.PermissionError):
				doc.reject()
			with self.assertRaises(frappe.PermissionError):
				doc.submit()

		doc.reload()
		self.assertEqual((doc.docstatus, doc.status), (0, "Draft"))

	def test_approved_qty_not_writable_without_level_1(self):
		dn = self.make_delivery_note(10)
		user = self.make_user("rma-sales-user@example.com", ["Sales User"])

		with self.set_user(user):
			doc = frappe.new_doc("Return Authorization")
			doc.naming_series = "RMA-.YYYY.-"
			doc.delivery_note = dn.name
			doc.reason = "x"
			doc.append(
				"items",
				{
					"dn_detail": dn.items[0].name,
					"item_code": TEST_ITEM,
					"requested_qty": 5,
					"approved_qty": 5,
				},
			)
			doc.insert()

		self.assertEqual(
			frappe.db.get_value("Return Authorization Item", doc.items[0].name, "approved_qty"), 0
		)

	# AC-13

	def test_direct_return_unchanged_and_per_returned_updates(self):
		dn = self.make_delivery_note(10)

		ret = make_sales_return(dn.name)
		self.assertFalse(ret.return_authorization)
		ret.insert()
		ret.submit()

		dn.reload()
		self.assertEqual(dn.items[0].returned_qty, 10)
		self.assertEqual(dn.per_returned, 100)

	def test_direct_return_does_not_need_an_authorization_when_one_exists(self):
		dn = self.make_delivery_note(10)
		self.make_authorization(dn, [3], submit=True)

		ret = make_sales_return(dn.name)
		ret.items[0].qty = -7
		ret.insert()
		ret.submit()
		self.assertEqual(ret.docstatus, 1)
