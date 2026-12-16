# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt

import frappe
from frappe.utils import add_days, getdate, today

from erpnext.accounts.doctype.rebate_agreement.rebate_agreement import set_expired_agreements
from erpnext.accounts.doctype.rebate_agreement.rebate_calculation import calculate_rebate
from erpnext.selling.doctype.customer.test_customer import make_customer
from erpnext.stock.doctype.item.test_item import make_item
from erpnext.tests.utils import ERPNextTestSuite

YEAR = getdate(today()).year + 1


def on(month: int, day: int):
	"""A date next year, so an Active agreement does not expire during a test run."""
	return getdate(f"{YEAR}-{month:02d}-{day:02d}")


def make_item_group(name: str, parent: str = "All Item Groups", is_group: int = 0) -> str:
	if not frappe.db.exists("Item Group", name):
		frappe.get_doc(
			{
				"doctype": "Item Group",
				"item_group_name": name,
				"parent_item_group": parent,
				"is_group": is_group,
			}
		).insert()
	return name


def make_agreement(**kwargs) -> "frappe.Document":
	"""An unsaved Rebate Agreement with the slabs 10,000 at 2% and 50,000 at 3%."""
	args = frappe._dict(kwargs)
	doc = frappe.new_doc("Rebate Agreement")
	doc.update(
		{
			"party_type": args.party_type or "Customer",
			"party": args.party or make_customer("_Test Rebate Customer"),
			"company": args.company or "_Test Company",
			"from_date": args.from_date or on(1, 1),
			"to_date": args.to_date or on(3, 31),
			"item": args.item,
			"item_group": args.item_group,
			"rebate_account": args.rebate_account or "Sales Expenses - _TC",
			"cost_center": args.cost_center if "cost_center" in args else "_Test Cost Center - _TC",
		}
	)
	for minimum_amount, rebate_percent in args.slabs or [(10000, 2), (50000, 3)]:
		doc.append("slabs", {"minimum_amount": minimum_amount, "rebate_percent": rebate_percent})

	if not args.do_not_save:
		doc.insert()
		if args.activate:
			doc.activate()
	return doc


class TestRebateAgreement(ERPNextTestSuite):
	def test_slab_minimums_must_rise(self):
		# AC-1
		for slabs in ([(10000, 2), (10000, 3)], [(50000, 2), (10000, 3)]):
			doc = make_agreement(slabs=slabs, do_not_save=True)
			with self.assertRaises(frappe.ValidationError) as cm:
				doc.insert()
			self.assertIn("Row 2", str(cm.exception))

	def test_slab_values_are_checked(self):
		# AC-1
		for slabs in ([], [(10000, 0)], [(10000, -1)], [(10000, 101)], [(-1, 2)]):
			doc = make_agreement(slabs=slabs, do_not_save=True)
			if not slabs:
				doc.slabs = []
			with self.assertRaises(frappe.ValidationError):
				doc.insert()

	def test_rising_slabs_save_as_draft(self):
		# AC-2
		doc = make_agreement()
		self.assertEqual(doc.status, "Draft")
		self.assertEqual(len(doc.slabs), 2)

	def test_dates_and_scope(self):
		doc = make_agreement(from_date=on(3, 31), to_date=on(1, 1), do_not_save=True)
		self.assertRaises(frappe.ValidationError, doc.insert)

		item = make_item().name
		doc = make_agreement(item=item, item_group="Products", do_not_save=True)
		self.assertRaises(frappe.ValidationError, doc.insert)

	def test_overlap_shared_day_is_rejected(self):
		# AC-3
		first = make_agreement(item_group="Products", activate=True)
		second = make_agreement(item_group="Products", from_date=on(3, 31), to_date=on(6, 30))
		with self.assertRaises(frappe.ValidationError) as cm:
			second.activate()
		self.assertIn(first.name, str(cm.exception))

	def test_overlap_contained_range_is_rejected(self):
		# AC-3
		make_agreement(item_group="Products", activate=True)
		inner = make_agreement(item_group="Products", from_date=on(2, 1), to_date=on(2, 15))
		self.assertRaises(frappe.ValidationError, inner.activate)

	def test_no_overlap_for_adjacent_dates_or_other_scope(self):
		# AC-4
		make_agreement(item_group="Products", activate=True)

		adjacent = make_agreement(item_group="Products", from_date=on(4, 1), to_date=on(6, 30))
		adjacent.activate()
		self.assertEqual(adjacent.status, "Active")

		other_party = make_agreement(
			item_group="Products", party=make_customer("_Test Rebate Customer 2"), activate=True
		)
		self.assertEqual(other_party.status, "Active")

		other_company = make_agreement(
			item_group="Products",
			company="_Test Company 1",
			rebate_account=frappe.db.get_value(
				"Account", {"company": "_Test Company 1", "root_type": "Expense", "is_group": 0}
			),
			cost_center=None,
			activate=True,
		)
		self.assertEqual(other_company.status, "Active")

		other_group = make_agreement(item_group=make_item_group("_Test Rebate Group"), activate=True)
		self.assertEqual(other_group.status, "Active")

	def test_draft_and_cancelled_are_ignored_by_overlap(self):
		# AC-4
		draft = make_agreement(item_group="Products")
		cancelled = make_agreement(item_group="Products")
		cancelled.cancel_agreement()
		self.assertEqual(cancelled.status, "Cancelled")

		active = make_agreement(item_group="Products", activate=True)
		self.assertEqual(active.status, "Active")
		self.assertEqual(draft.status, "Draft")

	def test_empty_scope_overlaps_any_item(self):
		# AC-4
		make_agreement(activate=True)
		item = make_item().name
		specific = make_agreement(item=item)
		self.assertRaises(frappe.ValidationError, specific.activate)

	def test_item_scope_overlaps_its_group_and_parent_group(self):
		# AC-4
		parent_group = make_item_group("_Test Rebate Parent Group", is_group=1)
		child_group = make_item_group("_Test Rebate Child Group", parent_group)
		item = make_item(properties={"item_group": child_group}).name

		make_agreement(item=item, activate=True)
		self.assertRaises(frappe.ValidationError, make_agreement(item_group=child_group).activate)
		self.assertRaises(frappe.ValidationError, make_agreement(item_group=parent_group).activate)

		other_item = make_item(properties={"item_group": make_item_group("_Test Rebate Other Group")}).name
		self.assertEqual(make_agreement(item=other_item, activate=True).status, "Active")

	def test_status_actions(self):
		# AC-17
		doc = make_agreement()
		doc.activate()
		self.assertEqual(doc.status, "Active")
		self.assertRaises(frappe.ValidationError, doc.activate)

		doc.cancel_agreement()
		self.assertEqual(doc.status, "Cancelled")
		self.assertRaises(frappe.ValidationError, doc.cancel_agreement)
		self.assertRaises(frappe.ValidationError, doc.activate)

	def test_status_cannot_be_set_through_the_api(self):
		# AC-17: `read_only` does not stop a REST save
		doc = make_agreement(do_not_save=True)
		doc.status = "Active"
		self.assertRaises(frappe.ValidationError, doc.insert)

		doc = make_agreement(activate=True)
		doc.status = "Draft"
		self.assertRaises(frappe.ValidationError, doc.save)

		cancelled = make_agreement()
		cancelled.cancel_agreement()
		cancelled.status = "Active"
		self.assertRaises(frappe.ValidationError, cancelled.save)

		active = make_agreement(party=make_customer("_Test Rebate Customer 2"), activate=True)
		active.status = "Expired"  # its To Date is still ahead
		self.assertRaises(frappe.ValidationError, active.save)

	def test_active_agreement_in_the_past_is_expired(self):
		# AC-17
		doc = make_agreement(from_date=add_days(today(), -60), to_date=add_days(today(), -30))
		doc.activate()
		self.assertEqual(doc.status, "Expired")

	def test_expiry_job(self):
		# AC-17
		doc = make_agreement(activate=True)
		frappe.db.set_value("Rebate Agreement", doc.name, "to_date", add_days(today(), -1))
		set_expired_agreements()
		self.assertEqual(frappe.db.get_value("Rebate Agreement", doc.name, "status"), "Expired")

		future = make_agreement(party=make_customer("_Test Rebate Customer 2"), activate=True)
		set_expired_agreements()
		self.assertEqual(frappe.db.get_value("Rebate Agreement", future.name, "status"), "Active")

	def test_permissions(self):
		# AC-18
		for doctype, manager_extra in (("Rebate Agreement", ()), ("Rebate Settlement", ("submit", "cancel"))):
			perms = {perm.role: perm for perm in frappe.get_meta(doctype).permissions}
			self.assertEqual(set(perms), {"Accounts User", "Accounts Manager"})

			user = perms["Accounts User"]
			for right in ("read", "write", "create"):
				self.assertTrue(user.get(right), f"{doctype}: Accounts User needs {right}")
			for right in ("submit", "cancel"):
				self.assertFalse(user.get(right), f"{doctype}: Accounts User must not {right}")

			manager = perms["Accounts Manager"]
			for right in ("read", "write", "create", *manager_extra):
				self.assertTrue(manager.get(right), f"{doctype}: Accounts Manager needs {right}")


class TestRebateCalculation(ERPNextTestSuite):
	def slabs(self):
		return [
			frappe._dict(minimum_amount=10000, rebate_percent=2),
			frappe._dict(minimum_amount=50000, rebate_percent=3),
		]

	def test_slab_boundaries_are_inclusive(self):
		# AC-9
		for total, percent, amount in (
			(9999.99, 0, 0),
			(10000, 2, 200),
			(49999.99, 2, 1000),
			(50000, 3, 1500),
			(80000, 3, 2400),
		):
			result = calculate_rebate(self.slabs(), total, 2)
			self.assertEqual((result.percent, result.amount), (percent, amount), total)

	def test_zero_or_negative_total_gives_nothing(self):
		# AC-8
		self.assertEqual(calculate_rebate(self.slabs(), 0, 2).amount, 0)
		self.assertEqual(calculate_rebate(self.slabs(), -2000, 2).amount, 0)

	def test_amount_is_rounded_to_precision(self):
		slabs = [frappe._dict(minimum_amount=0, rebate_percent=3)]
		self.assertEqual(calculate_rebate(slabs, 333.33, 2).amount, 10.00)
