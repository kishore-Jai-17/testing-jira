# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt

import frappe
from frappe.utils import add_days, flt, today

from erpnext.accounts.doctype.bank_transaction.test_bank_transaction import (
	create_bank_account,
	create_gl_account,
)
from erpnext.accounts.doctype.payment_entry.test_payment_entry import create_payment_entry
from erpnext.accounts.doctype.post_dated_cheque.post_dated_cheque import (
	notify_due_cheques,
	validate_payment_entry_cancel,
)
from erpnext.accounts.doctype.purchase_invoice.test_purchase_invoice import make_purchase_invoice
from erpnext.accounts.doctype.sales_invoice.test_sales_invoice import create_sales_invoice
from erpnext.tests.permission_test_utils import as_user, make_fenced_user
from erpnext.tests.utils import ERPNextTestSuite

COMPANY = "_Test Company"


class PostDatedChequeTestCase(ERPNextTestSuite):
	def setUp(self):
		frappe.set_user("Administrator")
		suffix = frappe.generate_hash(length=8)
		self.gl_account = create_gl_account("_Test PDC Bank " + suffix)
		self.bank_account = create_bank_account(
			gl_account=self.gl_account, bank_account_name="PDC Account " + suffix
		)
		frappe.db.set_value("Bank Account", self.bank_account, {"is_company_account": 1, "company": COMPANY})

	def make_cheque(self, **args):
		args = frappe._dict(args)
		direction = args.direction or "Received"
		doc = frappe.new_doc("Post Dated Cheque")
		doc.company = COMPANY
		doc.direction = direction
		doc.party_type = "Customer" if direction == "Received" else "Supplier"
		doc.party = args.party or ("_Test Customer" if direction == "Received" else "_Test Supplier")
		doc.bank_account = args.bank_account or self.bank_account
		doc.cheque_no = args.cheque_no or "CHQ-" + frappe.generate_hash(length=6)
		doc.cheque_date = args.cheque_date or today()
		doc.amount = args.amount if args.amount is not None else 100
		for invoice, allocated in args.get("references") or []:
			doc.append(
				"references",
				{
					"reference_doctype": "Sales Invoice" if direction == "Received" else "Purchase Invoice",
					"reference_name": invoice.name,
					"allocated_amount": allocated,
				},
			)
		if not args.get("unsaved"):
			doc.insert()
		return doc

	def make_sales_invoice(self, rate=100):
		return create_sales_invoice(rate=rate, qty=1)

	def make_purchase_invoice(self, rate=100):
		return make_purchase_invoice(rate=rate, qty=1, update_stock=0, do_not_save=False)

	def make_accounts_user(self, email, role="Accounts User"):
		user = make_fenced_user(email, [role])
		# a user kept across runs may have been disabled by an earlier one
		frappe.db.set_value("User", user, "enabled", 1)
		# Notification Log honours the user's opt-out, and a new user's setting starts switched off
		frappe.db.set_value("Notification Settings", user, "enabled", 1)
		return user

	def outstanding(self, invoice):
		return flt(frappe.db.get_value(invoice.doctype, invoice.name, "outstanding_amount"))

	def deposit(self, cheque):
		cheque.deposit()
		cheque.reload()
		return cheque


class TestPostDatedChequeRules(PostDatedChequeTestCase):
	"""The four rules of the ticket: AC-1, AC-2, AC-3 and AC-5."""

	# AC-1 (rule 1)
	def test_cheque_no_is_unique_per_bank_account(self):
		self.make_cheque(cheque_no="000123")
		with self.assertRaisesRegex(frappe.ValidationError, "already exists"):
			self.make_cheque(cheque_no="000123")

	def test_same_cheque_no_on_another_bank_account_is_allowed(self):
		other = create_bank_account(
			gl_account=create_gl_account("_Test PDC Bank B " + frappe.generate_hash(length=6)),
			bank_account_name="PDC Account B " + frappe.generate_hash(length=6),
		)
		frappe.db.set_value("Bank Account", other, {"is_company_account": 1, "company": COMPANY})
		self.make_cheque(cheque_no="000123")
		self.make_cheque(cheque_no="000123", bank_account=other)

	def test_cheque_no_is_reusable_after_cancel(self):
		first = self.make_cheque(cheque_no="000123")
		first.cancel_cheque()
		self.make_cheque(cheque_no="000123")

	def test_bounced_cheque_still_blocks_its_number(self):
		first = self.make_cheque(cheque_no="000123", references=[])
		self.deposit(first)
		first.bounce("Insufficient funds")
		with self.assertRaisesRegex(frappe.ValidationError, "already exists"):
			self.make_cheque(cheque_no="000123")

	def test_cheque_no_is_trimmed_and_compared_exactly(self):
		first = self.make_cheque(cheque_no=" 000123 ")
		self.assertEqual(first.cheque_no, "000123")
		with self.assertRaisesRegex(frappe.ValidationError, "already exists"):
			self.make_cheque(cheque_no="000123")
		self.make_cheque(cheque_no="123")

	def test_resaving_a_cheque_does_not_clash_with_itself(self):
		cheque = self.make_cheque(cheque_no="000123")
		cheque.amount = 150
		cheque.save()

	# AC-2 (rule 2)
	def test_cannot_deposit_before_cheque_date(self):
		invoice = self.make_sales_invoice()
		cheque = self.make_cheque(cheque_date=add_days(today(), 1), references=[(invoice, 100)])
		with self.assertRaisesRegex(frappe.ValidationError, "cannot be deposited before"):
			cheque.deposit()
		cheque.reload()
		self.assertEqual(cheque.status, "Received")
		self.assertFalse(cheque.payment_entry)
		self.assertEqual(self.outstanding(invoice), 100)

	def test_can_deposit_on_cheque_date(self):
		invoice = self.make_sales_invoice()
		cheque = self.make_cheque(cheque_date=today(), references=[(invoice, 100)])
		self.deposit(cheque)
		self.assertEqual(cheque.status, "Deposited")

	# AC-3 (rule 3)
	def test_allocation_above_outstanding_is_rejected_on_save(self):
		invoice = self.make_sales_invoice(rate=100)
		with self.assertRaisesRegex(frappe.ValidationError, invoice.name):
			self.make_cheque(amount=200, references=[(invoice, 150)])

	def test_allocation_equal_to_outstanding_is_accepted(self):
		invoice = self.make_sales_invoice(rate=100)
		cheque = self.make_cheque(amount=100, references=[(invoice, 100)])
		self.assertEqual(flt(cheque.references[0].outstanding_amount), 100)

	def test_allocation_above_cheque_amount_is_rejected(self):
		invoice = self.make_sales_invoice(rate=100)
		with self.assertRaisesRegex(frappe.ValidationError, "cheque amount"):
			self.make_cheque(amount=50, references=[(invoice, 100)])

	def test_allocation_is_checked_again_at_deposit(self):
		invoice = self.make_sales_invoice(rate=100)
		cheque = self.make_cheque(references=[(invoice, 100)])
		# the invoice is paid by something else after the cheque was saved
		create_payment_entry(
			payment_type="Receive",
			party_type="Customer",
			party="_Test Customer",
			paid_from="Debtors - _TC",
			paid_to="_Test Bank - _TC",
			paid_amount=60,
			save=True,
			submit=True,
		).reload()
		frappe.db.set_value("Sales Invoice", invoice.name, "outstanding_amount", 40)
		with self.assertRaisesRegex(frappe.ValidationError, "outstanding"):
			cheque.deposit()
		cheque.reload()
		self.assertEqual(cheque.status, "Received")
		self.assertFalse(frappe.db.exists("Payment Entry", {"reference_no": cheque.cheque_no}))

	def test_reference_must_belong_to_the_party(self):
		invoice = self.make_sales_invoice()
		with self.assertRaisesRegex(frappe.ValidationError, "does not belong"):
			self.make_cheque(party="_Test Customer 1", references=[(invoice, 100)])

	# AC-5 (rule 4)
	def test_bounce_restores_invoice_outstanding(self):
		invoice = self.make_sales_invoice(rate=100)
		cheque = self.make_cheque(references=[(invoice, 100)])
		self.deposit(cheque)
		self.assertEqual(self.outstanding(invoice), 0)

		cheque.bounce("Signature mismatch")
		cheque.reload()

		self.assertEqual(self.outstanding(invoice), 100)
		self.assertEqual(cheque.status, "Bounced")
		self.assertEqual(cheque.bounce_reason, "Signature mismatch")
		self.assertEqual(frappe.db.get_value("Payment Entry", cheque.payment_entry, "docstatus"), 2)


class TestPostDatedChequeActions(PostDatedChequeTestCase):
	# AC-4
	def test_deposit_creates_one_submitted_receive_payment_entry(self):
		invoice = self.make_sales_invoice(rate=100)
		cheque = self.make_cheque(cheque_no="000555", references=[(invoice, 100)])

		self.deposit(cheque)

		pe = frappe.get_doc("Payment Entry", cheque.payment_entry)
		self.assertEqual(pe.docstatus, 1)
		self.assertEqual(pe.payment_type, "Receive")
		self.assertEqual(pe.party, "_Test Customer")
		self.assertEqual(flt(pe.paid_amount), 100)
		self.assertEqual(pe.reference_no, "000555")
		self.assertEqual(str(pe.reference_date), str(cheque.cheque_date))
		self.assertEqual(pe.paid_to, self.gl_account)
		self.assertEqual(
			[(r.reference_name, flt(r.allocated_amount)) for r in pe.references], [(invoice.name, 100)]
		)
		self.assertEqual(cheque.status, "Deposited")

	def test_deposit_of_an_issued_cheque_pays(self):
		invoice = self.make_purchase_invoice(rate=100)
		cheque = self.make_cheque(direction="Issued", references=[(invoice, 100)])
		self.assertEqual(cheque.status, "Issued")

		self.deposit(cheque)

		pe = frappe.get_doc("Payment Entry", cheque.payment_entry)
		self.assertEqual(pe.payment_type, "Pay")
		self.assertEqual(pe.paid_from, self.gl_account)
		self.assertEqual(self.outstanding(invoice), 0)

	def test_second_deposit_is_rejected_and_creates_no_second_payment_entry(self):
		cheque = self.make_cheque()
		self.deposit(cheque)
		with self.assertRaisesRegex(frappe.ValidationError, "cannot be changed"):
			cheque.deposit()
		self.assertEqual(frappe.db.count("Payment Entry", {"reference_no": cheque.cheque_no}), 1)

	def test_deposit_without_references_is_an_unallocated_advance(self):
		cheque = self.make_cheque(amount=250)
		self.deposit(cheque)
		pe = frappe.get_doc("Payment Entry", cheque.payment_entry)
		self.assertEqual(flt(pe.unallocated_amount), 250)

	def test_deposit_with_many_references_creates_one_payment_entry(self):
		invoices = [self.make_sales_invoice(rate=10) for _ in range(5)]
		cheque = self.make_cheque(amount=50, references=[(invoice, 10) for invoice in invoices])
		self.deposit(cheque)
		pe = frappe.get_doc("Payment Entry", cheque.payment_entry)
		self.assertEqual(len(pe.references), 5)
		self.assertEqual(frappe.db.count("Payment Entry", {"reference_no": cheque.cheque_no}), 1)

	def test_failed_deposit_leaves_nothing_behind(self):
		cheque = self.make_cheque()
		frappe.db.set_value("Bank Account", self.bank_account, "account", None)
		with self.assertRaises(frappe.ValidationError):
			cheque.deposit()
		cheque.reload()
		self.assertEqual(cheque.status, "Received")
		self.assertFalse(frappe.db.exists("Payment Entry", {"reference_no": cheque.cheque_no}))

	# AC-5
	def test_bounce_needs_a_reason(self):
		cheque = self.make_cheque()
		self.deposit(cheque)
		for reason in ("", "   "):
			with self.assertRaisesRegex(frappe.ValidationError, "reason"):
				cheque.bounce(reason)
		cheque.reload()
		self.assertEqual(cheque.status, "Deposited")

	def test_bounce_only_from_deposited(self):
		received = self.make_cheque()
		with self.assertRaisesRegex(frappe.ValidationError, "cannot be changed"):
			received.bounce("No funds")

		cleared = self.make_cheque()
		self.deposit(cleared)
		cleared.clear(today())
		with self.assertRaisesRegex(frappe.ValidationError, "cannot be changed"):
			cleared.bounce("No funds")

		returned = self.make_cheque()
		returned.return_cheque()
		with self.assertRaisesRegex(frappe.ValidationError, "cannot be changed"):
			returned.bounce("No funds")

	# AC-6
	def test_clear_sets_the_clearance_date_and_status(self):
		cheque = self.make_cheque()
		self.deposit(cheque)
		cheque.clear(add_days(today(), 2))
		cheque.reload()
		self.assertEqual(cheque.status, "Cleared")
		self.assertEqual(
			str(frappe.db.get_value("Payment Entry", cheque.payment_entry, "clearance_date")),
			add_days(today(), 2),
		)

	def test_clear_on_the_cheque_date_is_accepted_and_before_it_is_not(self):
		cheque = self.make_cheque(cheque_date=today())
		self.deposit(cheque)
		with self.assertRaisesRegex(frappe.ValidationError, "before"):
			cheque.clear(add_days(today(), -1))
		cheque.reload()
		self.assertEqual(cheque.status, "Deposited")
		cheque.clear(today())
		self.assertEqual(cheque.status, "Cleared")

	# AC-7
	def test_return_and_cancel_create_no_payment_entry(self):
		for action, status in (("return_cheque", "Returned"), ("cancel_cheque", "Cancelled")):
			cheque = self.make_cheque()
			getattr(cheque, action)()
			cheque.reload()
			self.assertEqual(cheque.status, status)
			self.assertFalse(cheque.payment_entry)
			self.assertFalse(frappe.db.exists("Payment Entry", {"reference_no": cheque.cheque_no}))

	def test_return_and_cancel_are_rejected_after_deposit(self):
		cheque = self.make_cheque()
		self.deposit(cheque)
		for action in ("return_cheque", "cancel_cheque"):
			with self.assertRaisesRegex(frappe.ValidationError, "cannot be changed"):
				getattr(cheque, action)()

	def test_deposit_is_rejected_from_closed_statuses(self):
		for action in ("return_cheque", "cancel_cheque"):
			cheque = self.make_cheque()
			getattr(cheque, action)()
			with self.assertRaisesRegex(frappe.ValidationError, "cannot be changed"):
				cheque.deposit()

	# AC-8
	def test_saving_a_cheque_posts_nothing(self):
		invoice = self.make_sales_invoice(rate=100)
		gl_before = frappe.db.count("GL Entry")
		ple_before = frappe.db.count("Payment Ledger Entry")
		pe_before = frappe.db.count("Payment Entry")

		cheque = self.make_cheque(cheque_date=add_days(today(), 30), references=[(invoice, 100)])
		cheque.save()

		self.assertEqual(frappe.db.count("GL Entry"), gl_before)
		self.assertEqual(frappe.db.count("Payment Ledger Entry"), ple_before)
		self.assertEqual(frappe.db.count("Payment Entry"), pe_before)
		self.assertEqual(self.outstanding(invoice), 100)

	# AC-12
	def test_status_cannot_be_edited_by_hand(self):
		cheque = self.make_cheque()
		payment_entry = create_payment_entry(save=True, submit=True)
		for fieldname, value in (
			("status", "Cleared"),
			("payment_entry", payment_entry.name),
			("bounce_reason", "x"),
		):
			cheque.reload()
			cheque.set(fieldname, value)
			with self.assertRaisesRegex(frappe.ValidationError, "cannot be edited"):
				cheque.save()
		self.assertEqual(frappe.db.get_value("Post Dated Cheque", cheque.name, "status"), "Received")

	def test_status_is_derived_from_direction_on_insert(self):
		cheque = self.make_cheque(unsaved=True)
		cheque.status = "Cleared"
		cheque.insert()
		self.assertEqual(cheque.status, "Received")

		issued = self.make_cheque(direction="Issued", unsaved=True)
		issued.status = "Received"
		issued.insert()
		self.assertEqual(issued.status, "Issued")

	def test_business_fields_are_frozen_after_deposit(self):
		cheque = self.make_cheque()
		self.deposit(cheque)
		cheque = frappe.get_doc("Post Dated Cheque", cheque.name)
		cheque.amount = 999
		with self.assertRaisesRegex(frappe.ValidationError, "can no longer be edited"):
			cheque.save()

	def test_a_deposited_cheque_cannot_be_deleted(self):
		cheque = self.make_cheque()
		self.deposit(cheque)
		with self.assertRaisesRegex(frappe.ValidationError, "cannot be deleted"):
			frappe.delete_doc("Post Dated Cheque", cheque.name)

		open_cheque = self.make_cheque()
		frappe.delete_doc("Post Dated Cheque", open_cheque.name)
		self.assertFalse(frappe.db.exists("Post Dated Cheque", open_cheque.name))

	def test_direct_cancel_of_the_payment_entry_is_blocked_but_other_entries_are_not(self):
		cheque = self.make_cheque()
		self.deposit(cheque)
		pe = frappe.get_doc("Payment Entry", cheque.payment_entry)
		with self.assertRaisesRegex(frappe.ValidationError, "Use Bounce"):
			pe.cancel()

		other = create_payment_entry(save=True, submit=True)
		validate_payment_entry_cancel(other)
		other.cancel()
		self.assertEqual(other.docstatus, 2)

	# AC-9
	def test_actions_need_write_permission(self):
		cheque = self.make_cheque()
		deposited = self.make_cheque()
		self.deposit(deposited)
		nobody = make_fenced_user("pdc-nobody@example.com", ["Sales User"])

		with as_user(nobody):
			for doc, action, args in (
				(cheque, "deposit", ()),
				(cheque, "return_cheque", ()),
				(cheque, "cancel_cheque", ()),
				(deposited, "bounce", ("reason",)),
				(deposited, "clear", (today(),)),
			):
				with self.assertRaises(frappe.PermissionError):
					getattr(frappe.get_doc("Post Dated Cheque", doc.name), action)(*args)

		self.assertEqual(frappe.db.get_value("Post Dated Cheque", cheque.name, "status"), "Received")
		self.assertEqual(frappe.db.get_value("Post Dated Cheque", deposited.name, "status"), "Deposited")

	def test_deposit_needs_permission_to_create_a_payment_entry(self):
		cheque = self.make_cheque()
		user = make_fenced_user("pdc-no-payment@example.com", ["Accounts User"])
		with as_user(user), self.patch_payment_entry_create_permission():
			with self.assertRaises(frappe.PermissionError):
				frappe.get_doc("Post Dated Cheque", cheque.name).deposit()
		self.assertEqual(frappe.db.get_value("Post Dated Cheque", cheque.name, "status"), "Received")

	def patch_payment_entry_create_permission(self):
		from unittest.mock import patch

		original = frappe.has_permission

		def has_permission(doctype=None, ptype="read", *args, **kwargs):
			if doctype == "Payment Entry" and ptype == "create":
				if kwargs.get("throw"):
					frappe.throw("Not permitted", frappe.PermissionError)
				return False
			return original(doctype, ptype, *args, **kwargs)

		return patch("frappe.has_permission", has_permission)


class TestPostDatedChequeNotification(PostDatedChequeTestCase):
	# AC-10
	def setUp(self):
		super().setUp()
		frappe.db.delete("Post Dated Cheque")
		frappe.db.delete("Notification Log", {"subject": ("like", "Post dated cheques due%")})
		self.users = [self.make_accounts_user(f"pdc-accounts-{i}@example.com") for i in range(3)]

	def logs(self, user):
		return frappe.get_all(
			"Notification Log",
			filters={"for_user": user, "subject": ("like", "Post dated cheques due%")},
			fields=["name", "email_content"],
		)

	def test_each_accounts_user_gets_one_notice_listing_the_due_cheques(self):
		self.make_cheque(cheque_no="DUE-TODAY", cheque_date=today())
		self.make_cheque(cheque_no="DUE-YESTERDAY", cheque_date=add_days(today(), -1))
		self.make_cheque(cheque_no="DUE-ISSUED", direction="Issued", cheque_date=add_days(today(), -5))

		notify_due_cheques()

		for user in self.users:
			logs = self.logs(user)
			self.assertEqual(len(logs), 1)
			for cheque_no in ("DUE-TODAY", "DUE-YESTERDAY", "DUE-ISSUED"):
				self.assertIn(cheque_no, logs[0].email_content)

	def test_nothing_due_creates_no_notice(self):
		self.make_cheque(cheque_date=add_days(today(), 1))
		notify_due_cheques()
		self.assertFalse(any(self.logs(user) for user in self.users))

	def test_only_received_and_issued_cheques_are_listed(self):
		self.make_cheque(cheque_no="DEPOSITED-ONE")
		deposited = frappe.get_all("Post Dated Cheque", filters={"cheque_no": "DEPOSITED-ONE"}, pluck="name")[
			0
		]
		self.deposit(frappe.get_doc("Post Dated Cheque", deposited))
		self.make_cheque(cheque_no="TOMORROW-ONE", cheque_date=add_days(today(), 1))
		self.make_cheque(cheque_no="DUE-ONE")

		notify_due_cheques()

		content = self.logs(self.users[0])[0].email_content
		self.assertIn("DUE-ONE", content)
		self.assertNotIn("DEPOSITED-ONE", content)
		self.assertNotIn("TOMORROW-ONE", content)

	def test_disabled_users_and_users_without_the_role_are_not_notified(self):
		self.make_cheque()
		disabled = self.make_accounts_user("pdc-disabled@example.com")
		frappe.db.set_value("User", disabled, "enabled", 0)
		other = self.make_accounts_user("pdc-sales@example.com", role="Sales User")

		notify_due_cheques()

		self.assertFalse(self.logs(disabled))
		self.assertFalse(self.logs(other))

	def test_a_second_run_on_the_same_day_creates_no_duplicates(self):
		self.make_cheque()
		notify_due_cheques()
		notify_due_cheques()
		self.assertEqual(len(self.logs(self.users[0])), 1)

	def test_a_failing_notification_does_not_raise(self):
		from unittest.mock import patch

		self.make_cheque()
		with patch(
			"erpnext.accounts.doctype.post_dated_cheque.post_dated_cheque.make_notification_logs",
			side_effect=Exception("mail down"),
		):
			notify_due_cheques()

	def test_the_job_is_scheduled_daily(self):
		self.assertIn(
			"erpnext.accounts.doctype.post_dated_cheque.post_dated_cheque.notify_due_cheques",
			frappe.get_hooks("scheduler_events")["daily_maintenance"],
		)
