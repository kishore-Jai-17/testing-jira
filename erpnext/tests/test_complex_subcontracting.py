# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt

import frappe

from erpnext.controllers.tests.test_subcontracting_controller import get_subcontracting_order
from erpnext.subcontracting.doctype.subcontracting_order.subcontracting_order import (
	make_subcontracting_receipt,
)
from erpnext.subcontracting.doctype.subcontracting_order.test_subcontracting_order import (
	get_subcontracting_order_sharing_a_raw_material,
	transfer_shared_raw_material,
)
from erpnext.tests.utils import ERPNextTestSuite

SA7 = "Subcontracted Item SA7"
SHARED_RM_ITEM = "Subcontracted Item Shared RM"


class TestComplexSubcontracting(ERPNextTestSuite):
	"""Life cycle of a Subcontracting Order: transfers, receipts, closing and cancelling.

	The order has two finished goods (10 each) whose BOMs share one raw material
	(`Subcontracted SRM Item 1`, 10 per finished good), so the transfer status is
	counted per raw material across both rows.
	"""

	def get_status(self, sco):
		return frappe.db.get_value("Subcontracting Order", sco.name, "status")

	def get_per_received(self, sco):
		return frappe.db.get_value("Subcontracting Order", sco.name, "per_received")

	def make_transferred_order(self):
		sco = get_subcontracting_order_sharing_a_raw_material()
		transfer_shared_raw_material(sco, SA7, 10)
		transfer_shared_raw_material(sco, SHARED_RM_ITEM, 10)
		return sco

	def make_receipt(self, sco, qty_by_item=None, submit=True):
		scr = make_subcontracting_receipt(sco.name)
		for row in scr.items:
			if qty_by_item and row.item_code in qty_by_item:
				row.qty = qty_by_item[row.item_code]
		scr.save()
		if submit:
			scr.submit()
		return scr

	def test_transfer_status_is_counted_per_raw_material_across_rows(self):
		"""AC-1"""
		sco = get_subcontracting_order_sharing_a_raw_material()
		self.assertEqual(sco.status, "Open")
		self.assertEqual({row.rm_item_code for row in sco.supplied_items}, {"Subcontracted SRM Item 1"})
		self.assertEqual(len(sco.supplied_items), 2)

		# half of the raw material required by the order (20) is still missing
		transfer_shared_raw_material(sco, SA7, 10)
		self.assertEqual(self.get_status(sco), "Partial Material Transferred")

		# the whole requirement of the raw material is sent against the first row only:
		# the second row has nothing, yet the raw material is fully supplied across rows
		transfer_shared_raw_material(sco, SA7, 10)
		self.assertEqual(
			{row.main_item_code: row.total_supplied_qty for row in sco.reload().supplied_items},
			{SA7: 20, SHARED_RM_ITEM: 0},
		)
		self.assertEqual(self.get_status(sco), "Material Transferred")

		# the same total sent in smaller steps over both rows reaches the same status
		sco = get_subcontracting_order_sharing_a_raw_material()
		transfer_shared_raw_material(sco, SA7, 10)
		transfer_shared_raw_material(sco, SHARED_RM_ITEM, 5)
		self.assertEqual(self.get_status(sco), "Partial Material Transferred")
		transfer_shared_raw_material(sco, SHARED_RM_ITEM, 5)
		self.assertEqual(self.get_status(sco), "Material Transferred")

	def test_receipts_move_the_order_to_partially_received_then_completed(self):
		"""AC-2"""
		sco = self.make_transferred_order()
		self.assertEqual(self.get_status(sco), "Material Transferred")

		self.make_receipt(sco, {SA7: 4})
		self.assertEqual(self.get_status(sco), "Partially Received")
		self.assertLess(self.get_per_received(sco), 100)
		self.assertEqual(
			{row.item_code: row.received_qty for row in sco.reload().items}, {SA7: 4, SHARED_RM_ITEM: 10}
		)

		# the receipt of the balance of each finished good completes the order
		scr2 = make_subcontracting_receipt(sco.name)
		self.assertEqual({row.item_code: row.qty for row in scr2.items}, {SA7: 6})
		scr2.save()
		scr2.submit()

		self.assertGreaterEqual(self.get_per_received(sco), 100)
		self.assertEqual(self.get_status(sco), "Completed")
		self.assertEqual(
			{row.item_code: row.received_qty for row in sco.reload().items}, {SA7: 10, SHARED_RM_ITEM: 10}
		)

	def test_closed_order_refuses_a_receipt_and_reopens_by_refreshing_the_status(self):
		"""AC-3"""
		sco = self.make_transferred_order()
		self.make_receipt(sco, {SA7: 4})
		sco.reload()

		sco.update_status("Closed")
		self.assertEqual(self.get_status(sco), "Closed")

		scr = make_subcontracting_receipt(sco.name)
		scr.save()
		with self.assertRaises(frappe.ValidationError) as ctx:
			scr.submit()
		self.assertIn("Closed", str(ctx.exception))
		self.assertEqual(self.get_status(sco), "Closed")

		sco.reload()
		sco.update_status()
		self.assertEqual(self.get_status(sco), "Partially Received")

	def test_cancelling_the_last_receipt_gives_partially_received(self):
		"""AC-4"""
		sco = self.make_transferred_order()
		first = self.make_receipt(sco, {SA7: 4})
		last = self.make_receipt(sco)
		self.assertEqual(self.get_status(sco), "Completed")

		last.reload()
		last.cancel()

		self.assertEqual(self.get_status(sco), "Partially Received")
		self.assertLess(self.get_per_received(sco), 100)
		self.assertEqual(frappe.db.get_value("Subcontracting Receipt", first.name, "docstatus"), 1)

	def test_receipt_row_with_no_accepted_and_no_rejected_qty_is_refused(self):
		"""AC-5"""
		sco = get_subcontracting_order_sharing_a_raw_material()
		scr = make_subcontracting_receipt(sco.name)
		self.assertEqual(len(scr.items), 2)
		scr.items[1].qty = 0
		scr.items[1].rejected_qty = 0

		with self.assertRaises(frappe.ValidationError) as ctx:
			scr.save()

		self.assertIn(
			"Row 2: Accepted Qty and Rejected Qty can't be zero at the same time.",
			str(ctx.exception),
		)
		self.assertNotIn("Row 1: Accepted", str(ctx.exception))
