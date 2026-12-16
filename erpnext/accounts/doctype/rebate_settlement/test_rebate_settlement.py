# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt

import frappe
from frappe.core.doctype.user_permission.test_user_permission import create_user
from frappe.utils import add_days, flt, today

from erpnext.accounts.doctype.accounting_period.accounting_period import ClosedAccountingPeriod
from erpnext.accounts.doctype.purchase_invoice.test_purchase_invoice import make_purchase_invoice
from erpnext.accounts.doctype.rebate_agreement.test_rebate_agreement import make_agreement, make_item_group
from erpnext.accounts.doctype.sales_invoice.test_sales_invoice import create_sales_invoice
from erpnext.buying.doctype.supplier.test_supplier import create_supplier
from erpnext.selling.doctype.customer.test_customer import make_customer
from erpnext.stock.doctype.item.test_item import make_item
from erpnext.tests.utils import ERPNextTestSuite

# Agreement runs from 60 days ago to 30 days ahead; the settlement period is 30 days ago to 5 days ago.
AGREEMENT_FROM = add_days(today(), -60)
AGREEMENT_TO = add_days(today(), 30)
PERIOD_FROM = add_days(today(), -30)
PERIOD_TO = add_days(today(), -5)
MID = add_days(today(), -15)


def make_non_stock_item(code: str, item_group: str = "Products") -> str:
	return make_item(code, properties={"is_stock_item": 0, "item_group": item_group}).name


def sales_invoice(customer: str, posting_date, amount: float, item: str, **kwargs):
	return create_sales_invoice(
		customer=customer,
		posting_date=posting_date,
		item_code=item,
		qty=kwargs.pop("qty", 1),
		rate=amount,
		warehouse="Stores - _TC",
		**kwargs,
	)


def purchase_invoice(supplier: str, posting_date, amount: float, item: str, **kwargs):
	pi = make_purchase_invoice(
		supplier=supplier,
		posting_date=posting_date,
		item_code=item,
		qty=kwargs.pop("qty", 1),
		rate=amount,
		do_not_save=True,
		**kwargs,
	)
	pi.set_posting_time = 1
	pi.posting_date = posting_date
	if not kwargs.get("do_not_submit"):
		pi.insert()
		pi.submit()
	return pi


class RebateTestCase(ERPNextTestSuite):
	def setUp(self):
		self.customer = make_customer("_Test Rebate Customer")
		self.supplier = create_supplier(supplier_name="_Test Rebate Supplier").name
		self.item = make_non_stock_item("_Test Rebate Item A")
		self.group = make_item_group("_Test Rebate Group B")
		self.other_item = make_non_stock_item("_Test Rebate Item B", self.group)

	def make_agreement(self, **kwargs):
		kwargs.setdefault("from_date", AGREEMENT_FROM)
		kwargs.setdefault("to_date", AGREEMENT_TO)
		kwargs.setdefault("activate", True)
		return make_agreement(**kwargs)

	def make_settlement(self, agreement, from_date=PERIOD_FROM, to_date=PERIOD_TO, submit=False):
		doc = frappe.new_doc("Rebate Settlement")
		doc.update(
			{
				"agreement": agreement.name,
				"from_date": from_date,
				"to_date": to_date,
				"posting_date": today(),
			}
		)
		doc.insert()
		if submit:
			doc.submit()
		return doc


class TestRebateSettlement(RebateTestCase):
	def test_only_submitted_invoices_of_the_party_are_loaded(self):
		# AC-5
		agreement = self.make_agreement()
		kept = sales_invoice(self.customer, MID, 20000, self.item)
		sales_invoice(self.customer, MID, 5000, self.item, do_not_submit=True)
		cancelled = sales_invoice(self.customer, MID, 7000, self.item)
		cancelled.cancel()
		sales_invoice(make_customer("_Test Rebate Customer 2"), MID, 9000, self.item)

		settlement = self.make_settlement(agreement)
		self.assertEqual([row.invoice for row in settlement.lines], [kept.name])
		self.assertEqual(settlement.total_amount, 20000)

	def test_supplier_settlement_loads_purchase_invoices(self):
		# AC-5
		agreement = self.make_agreement(party_type="Supplier", party=self.supplier)
		kept = purchase_invoice(self.supplier, MID, 20000, self.item)
		purchase_invoice(self.supplier, MID, 5000, self.item, do_not_submit=True)
		sales_invoice(self.customer, MID, 9000, self.item)

		settlement = self.make_settlement(agreement)
		self.assertEqual([row.invoice for row in settlement.lines], [kept.name])
		self.assertEqual(settlement.lines[0].invoice_doctype, "Purchase Invoice")

	def test_period_edges_are_inclusive(self):
		# AC-6
		agreement = self.make_agreement()
		before = sales_invoice(self.customer, add_days(PERIOD_FROM, -1), 1000, self.item)
		start = sales_invoice(self.customer, PERIOD_FROM, 2000, self.item)
		end = sales_invoice(self.customer, PERIOD_TO, 3000, self.item)
		after = sales_invoice(self.customer, add_days(PERIOD_TO, 1), 4000, self.item)

		settlement = self.make_settlement(agreement)
		invoices = {row.invoice for row in settlement.lines}
		self.assertEqual(invoices, {start.name, end.name})
		self.assertNotIn(before.name, invoices)
		self.assertNotIn(after.name, invoices)

	def test_period_outside_agreement_is_rejected(self):
		# AC-6
		agreement = self.make_agreement()
		for from_date, to_date in (
			(add_days(AGREEMENT_FROM, -1), PERIOD_TO),
			(PERIOD_FROM, add_days(AGREEMENT_TO, 1)),
			(PERIOD_TO, PERIOD_FROM),
		):
			with self.assertRaises(frappe.ValidationError):
				self.make_settlement(agreement, from_date, to_date)

		# the agreement's own first and last day are allowed
		self.make_settlement(agreement, AGREEMENT_FROM, AGREEMENT_TO)

	def test_returns_reduce_the_total(self):
		# AC-7
		agreement = self.make_agreement()
		original = sales_invoice(self.customer, MID, 60000, self.item)
		sales_invoice(
			self.customer,
			MID,
			1000,
			self.item,
			is_return=1,
			return_against=original.name,
			qty=-15,
		)

		settlement = self.make_settlement(agreement)
		self.assertEqual(settlement.total_amount, 45000)
		self.assertEqual(settlement.rebate_percent, 2)
		self.assertEqual(settlement.rebate_amount, 900)
		self.assertEqual(sum(1 for row in settlement.lines if row.is_return), 1)

	def test_return_larger_than_invoices_gives_no_rebate(self):
		# AC-8
		agreement = self.make_agreement()
		earlier = sales_invoice(self.customer, add_days(PERIOD_FROM, -10), 20000, self.item)
		sales_invoice(self.customer, MID, 10000, self.item)
		sales_invoice(self.customer, MID, 12000, self.item, is_return=1, return_against=earlier.name, qty=-1)

		settlement = self.make_settlement(agreement)
		self.assertEqual(settlement.total_amount, -2000)
		self.assertEqual(settlement.rebate_amount, 0)
		with self.assertRaises(frappe.ValidationError) as cm:
			settlement.submit()
		self.assertIn("Rebate amount must be greater than zero", str(cm.exception))

	def test_empty_period_cannot_be_submitted(self):
		# AC-8
		settlement = self.make_settlement(self.make_agreement())
		self.assertEqual(len(settlement.lines), 0)
		self.assertRaises(frappe.ValidationError, settlement.submit)

	def test_slab_minimums_apply_to_the_whole_total(self):
		# AC-9
		agreement = self.make_agreement()
		for total, percent, amount in (
			(9999.99, 0, 0),
			(10000, 2, 200),
			(49999.99, 2, 1000),
			(50000, 3, 1500),
		):
			invoice = sales_invoice(self.customer, MID, total, self.item)
			settlement = self.make_settlement(agreement)
			self.assertEqual((settlement.rebate_percent, settlement.rebate_amount), (percent, amount), total)
			invoice.cancel()

	def test_item_and_item_group_filters(self):
		# AC-10
		sales_invoice(self.customer, MID, 11000, self.item)
		sales_invoice(self.customer, MID, 22000, self.other_item)

		by_group = self.make_agreement(item_group=self.group)
		self.assertEqual(self.make_settlement(by_group).total_amount, 22000)

		by_item = self.make_agreement(item=self.item, from_date=AGREEMENT_FROM, to_date=AGREEMENT_TO)
		self.assertEqual(self.make_settlement(by_item).total_amount, 11000)

		everything = self.make_agreement(party=make_customer("_Test Rebate Customer 3"))
		sales_invoice(everything.party, MID, 5000, self.item)
		sales_invoice(everything.party, MID, 6000, self.other_item)
		self.assertEqual(self.make_settlement(everything).total_amount, 11000)

	def test_client_values_are_recomputed(self):
		# AC-5, server first
		agreement = self.make_agreement()
		invoice = sales_invoice(self.customer, MID, 20000, self.item)

		doc = frappe.new_doc("Rebate Settlement")
		doc.update(
			{
				"agreement": agreement.name,
				"from_date": PERIOD_FROM,
				"to_date": PERIOD_TO,
				"posting_date": today(),
				"rebate_amount": 999999,
				"total_amount": 999999,
			}
		)
		doc.append(
			"lines",
			{
				"invoice_doctype": "Sales Invoice",
				"invoice": invoice.name,
				"invoice_item": invoice.items[0].name,
				"net_amount": 999999,
			},
		)
		doc.insert()
		self.assertEqual(doc.total_amount, 20000)
		self.assertEqual(doc.rebate_amount, 400)
		self.assertEqual([flt(row.net_amount) for row in doc.lines], [20000])

	def test_tampered_amount_is_recomputed_at_submit(self):
		# AC-8, AC-12, server first: a submit request carries client values
		agreement = self.make_agreement()
		sales_invoice(self.customer, MID, 20000, self.item)
		doc = self.make_settlement(agreement)

		doc.rebate_amount = 999999
		doc.total_amount = 999999
		doc.rebate_percent = 99
		doc.submit()

		self.assertEqual(doc.total_amount, 20000)
		self.assertEqual(doc.rebate_amount, 400)
		je = frappe.get_doc("Journal Entry", doc.journal_entry)
		self.assertEqual(je.total_debit, 400)

	def test_invoice_lines_cannot_be_loaded_into_a_submitted_settlement(self):
		agreement = self.make_agreement()
		sales_invoice(self.customer, MID, 20000, self.item)
		doc = self.make_settlement(agreement, submit=True)
		self.assertRaises(frappe.ValidationError, doc.get_invoice_lines)

	def test_line_cannot_be_settled_twice(self):
		# AC-11
		agreement = self.make_agreement()
		invoice = sales_invoice(self.customer, MID, 20000, self.item)
		first = self.make_settlement(agreement, submit=True)

		with self.assertRaises(frappe.ValidationError) as cm:
			self.make_settlement(agreement)
		self.assertIn(first.name, str(cm.exception))
		self.assertIn(invoice.name, str(cm.exception))

	def test_second_submit_over_same_lines_is_rejected(self):
		# AC-11: both saved while neither is submitted, so only the submit check can stop the second
		agreement = self.make_agreement()
		sales_invoice(self.customer, MID, 20000, self.item)
		first = self.make_settlement(agreement)
		second = self.make_settlement(agreement)

		first.submit()
		with self.assertRaises(frappe.ValidationError) as cm:
			second.submit()
		self.assertIn(first.name, str(cm.exception))

	def test_draft_and_cancelled_settlements_do_not_lock_lines(self):
		# AC-11, AC-14
		agreement = self.make_agreement()
		sales_invoice(self.customer, MID, 20000, self.item)
		self.make_settlement(agreement)  # draft

		cancelled = self.make_settlement(agreement, submit=True)
		cancelled.cancel()

		again = self.make_settlement(agreement, submit=True)
		self.assertEqual(again.docstatus, 1)

	def test_new_invoice_after_save_blocks_submit(self):
		# design decision 5
		agreement = self.make_agreement()
		sales_invoice(self.customer, MID, 20000, self.item)
		settlement = self.make_settlement(agreement)
		sales_invoice(self.customer, MID, 1000, self.item)
		self.assertRaises(frappe.ValidationError, settlement.submit)

	def test_customer_settlement_creates_journal_entry(self):
		# AC-12
		agreement = self.make_agreement()
		sales_invoice(self.customer, MID, 60000, self.item)
		settlement = self.make_settlement(agreement, submit=True)
		self.assertEqual(settlement.rebate_amount, 1800)

		je = frappe.get_doc("Journal Entry", settlement.journal_entry)
		self.assertEqual(je.docstatus, 1)
		self.assertIn(settlement.name, je.user_remark)
		self.assertEqual(je.posting_date, frappe.utils.getdate(settlement.posting_date))

		rebate, party = je.accounts
		self.assertEqual(rebate.account, agreement.rebate_account)
		self.assertEqual(rebate.debit_in_account_currency, 1800)
		self.assertEqual(rebate.cost_center, agreement.cost_center)
		self.assertEqual(party.account, "Debtors - _TC")
		self.assertEqual((party.party_type, party.party), ("Customer", self.customer))
		self.assertEqual(party.credit_in_account_currency, 1800)

		gl = frappe.get_all(
			"GL Entry",
			filters={"voucher_no": je.name, "is_cancelled": 0},
			fields=["account", "debit", "credit"],
		)
		self.assertEqual(sum(flt(row.debit) for row in gl), 1800)
		self.assertEqual(sum(flt(row.credit) for row in gl), 1800)

	def test_supplier_settlement_creates_journal_entry(self):
		# AC-13
		agreement = self.make_agreement(party_type="Supplier", party=self.supplier)
		purchase_invoice(self.supplier, MID, 60000, self.item)
		settlement = self.make_settlement(agreement, submit=True)
		self.assertEqual(settlement.rebate_amount, 1800)

		je = frappe.get_doc("Journal Entry", settlement.journal_entry)
		party, rebate = je.accounts
		self.assertEqual(party.account, "Creditors - _TC")
		self.assertEqual((party.party_type, party.party), ("Supplier", self.supplier))
		self.assertEqual(party.debit_in_account_currency, 1800)
		self.assertEqual(rebate.account, agreement.rebate_account)
		self.assertEqual(rebate.credit_in_account_currency, 1800)

	def test_cancel_cancels_journal_entry_and_frees_lines(self):
		# AC-14
		agreement = self.make_agreement()
		sales_invoice(self.customer, MID, 60000, self.item)
		settlement = self.make_settlement(agreement, submit=True)
		je_name = settlement.journal_entry

		settlement.cancel()
		self.assertEqual(frappe.db.get_value("Journal Entry", je_name, "docstatus"), 2)
		self.assertFalse(
			frappe.db.exists("GL Entry", {"voucher_no": je_name, "is_cancelled": 0}),
		)

		self.assertEqual(self.make_settlement(agreement).total_amount, 60000)

	def test_journal_entry_cannot_be_cancelled_on_its_own(self):
		# AC-14
		agreement = self.make_agreement()
		sales_invoice(self.customer, MID, 60000, self.item)
		settlement = self.make_settlement(agreement, submit=True)

		je = frappe.get_doc("Journal Entry", settlement.journal_entry)
		self.assertRaises(frappe.ValidationError, je.cancel)

	def test_closed_accounting_period_blocks_submit(self):
		# AC-15
		agreement = self.make_agreement()
		sales_invoice(self.customer, MID, 60000, self.item)

		period = frappe.get_doc(
			{
				"doctype": "Accounting Period",
				"period_name": "_Test Rebate Period",
				"company": "_Test Company",
				"start_date": today(),
				"end_date": today(),
				"closed_documents": [{"document_type": "Journal Entry", "closed": 1}],
			}
		).insert()

		# only the Journal Entry is closed: the settlement saves and its entry is refused
		# (a request rolls back on the error; the test does it by hand)
		settlement = self.make_settlement(agreement)
		frappe.db.savepoint("rebate_closed_period")
		with self.assertRaises(ClosedAccountingPeriod):
			settlement.submit()
		frappe.db.rollback(save_point="rebate_closed_period")
		self.assertEqual(frappe.db.get_value("Rebate Settlement", settlement.name, "docstatus"), 0)

		# the settlement itself is closed too: it cannot even be saved
		period.append("closed_documents", {"document_type": "Rebate Settlement", "closed": 1})
		period.save()
		with self.assertRaises(ClosedAccountingPeriod):
			self.make_settlement(agreement)

	def test_agreement_status_gates_settlement(self):
		# AC-17
		draft = self.make_agreement(activate=False)
		with self.assertRaises(frappe.ValidationError):
			self.make_settlement(draft)

		cancelled = self.make_agreement(activate=False)
		cancelled.cancel_agreement()
		with self.assertRaises(frappe.ValidationError):
			self.make_settlement(cancelled)

		expired = self.make_agreement(from_date=add_days(today(), -90), to_date=add_days(today(), -1))
		self.assertEqual(expired.status, "Expired")
		sales_invoice(self.customer, add_days(today(), -40), 20000, self.item)
		settlement = self.make_settlement(expired, add_days(today(), -60), add_days(today(), -10))
		self.assertEqual(settlement.total_amount, 20000)

	def test_agreement_with_submitted_settlement_is_protected(self):
		# AC-17
		agreement = self.make_agreement()
		sales_invoice(self.customer, MID, 20000, self.item)
		self.make_settlement(agreement, submit=True)

		self.assertRaises(frappe.ValidationError, agreement.cancel_agreement)

		agreement.reload()
		agreement.to_date = add_days(PERIOD_TO, -1)
		self.assertRaises(frappe.ValidationError, agreement.save)

	def test_get_invoice_lines_method(self):
		# AC-5
		agreement = self.make_agreement()
		invoice = sales_invoice(self.customer, MID, 20000, self.item)

		doc = frappe.new_doc("Rebate Settlement")
		doc.update(
			{
				"agreement": agreement.name,
				"from_date": PERIOD_FROM,
				"to_date": PERIOD_TO,
				"posting_date": today(),
			}
		)
		doc.get_invoice_lines()
		self.assertEqual([row.invoice for row in doc.lines], [invoice.name])

	def test_permissions_by_role(self):
		# AC-18
		agreement = self.make_agreement()
		user = create_user("rebate_accounts_user@example.com", "Accounts User")
		manager = create_user("rebate_accounts_manager@example.com", "Accounts Manager")
		outsider = create_user("rebate_outsider@example.com", "Sales User")

		for doctype in ("Rebate Agreement", "Rebate Settlement"):
			for ptype in ("read", "write", "create"):
				self.assertTrue(frappe.has_permission(doctype, ptype, user=user.name), (doctype, ptype))
				self.assertTrue(frappe.has_permission(doctype, ptype, user=manager.name), (doctype, ptype))
				self.assertFalse(frappe.has_permission(doctype, ptype, user=outsider.name), (doctype, ptype))

		self.assertFalse(frappe.has_permission("Rebate Settlement", "submit", user=user.name))
		self.assertFalse(frappe.has_permission("Rebate Settlement", "cancel", user=user.name))
		self.assertTrue(frappe.has_permission("Rebate Settlement", "submit", user=manager.name))
		self.assertTrue(frappe.has_permission("Rebate Settlement", "cancel", user=manager.name))

		with self.set_user(outsider.name):
			self.assertRaises(
				frappe.PermissionError,
				frappe.get_doc("Rebate Agreement", agreement.name).check_permission,
				"read",
			)
