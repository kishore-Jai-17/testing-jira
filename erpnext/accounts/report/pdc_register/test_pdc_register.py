# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt

import frappe

from erpnext.accounts.doctype.post_dated_cheque.test_post_dated_cheque import PostDatedChequeTestCase
from erpnext.accounts.report.pdc_register.pdc_register import execute
from erpnext.tests.permission_test_utils import as_user, make_fenced_user


class TestPDCRegister(PostDatedChequeTestCase):
	"""AC-11"""

	def setUp(self):
		super().setUp()
		frappe.db.delete("Post Dated Cheque")

	def run_report(self, **filters):
		return execute(frappe._dict(filters))[1]

	def numbers(self, rows):
		return [row.cheque_no for row in rows]

	def test_lists_all_cheques_with_their_columns(self):
		received = self.make_cheque(cheque_no="R-1", cheque_date="2026-12-10")
		deposited = self.make_cheque(cheque_no="D-1", cheque_date="2026-12-01")
		self.deposit(deposited)
		self.make_cheque(cheque_no="B-1", cheque_date="2026-12-12").return_cheque()

		columns, rows = execute(frappe._dict())

		self.assertEqual(
			[column["fieldname"] for column in columns],
			[
				"name",
				"direction",
				"party",
				"bank_account",
				"cheque_no",
				"cheque_date",
				"amount",
				"status",
				"payment_entry",
			],
		)
		self.assertEqual(sorted(self.numbers(rows)), ["B-1", "D-1", "R-1"])
		by_number = {row.cheque_no: row for row in rows}
		self.assertEqual(by_number["R-1"].status, "Received")
		self.assertEqual(by_number["R-1"].party, "_Test Customer")
		self.assertEqual(by_number["R-1"].bank_account, self.bank_account)
		self.assertEqual(by_number["R-1"].name, received.name)
		self.assertEqual(by_number["D-1"].status, "Deposited")
		self.assertTrue(by_number["D-1"].payment_entry)
		self.assertEqual(by_number["B-1"].status, "Returned")

	def test_party_and_status_filters_narrow_the_rows(self):
		self.make_cheque(cheque_no="A-1", party="_Test Customer")
		self.make_cheque(cheque_no="A-2", party="_Test Customer 1")
		self.make_cheque(cheque_no="A-3", party="_Test Customer").return_cheque()

		self.assertEqual(sorted(self.numbers(self.run_report(party="_Test Customer"))), ["A-1", "A-3"])
		self.assertEqual(self.numbers(self.run_report(status="Returned")), ["A-3"])
		self.assertEqual(self.numbers(self.run_report(party="_Test Customer", status="Received")), ["A-1"])

	def test_date_range_includes_both_boundaries(self):
		for number, date in (
			("DATE-09", "2026-12-09"),
			("DATE-10", "2026-12-10"),
			("DATE-20", "2026-12-20"),
			("DATE-21", "2026-12-21"),
		):
			self.make_cheque(cheque_no=number, cheque_date=date)

		rows = self.run_report(from_date="2026-12-10", to_date="2026-12-20")

		self.assertEqual(self.numbers(rows), ["DATE-10", "DATE-20"])

	def test_from_date_after_to_date_is_rejected(self):
		with self.assertRaises(frappe.ValidationError):
			self.run_report(from_date="2026-12-20", to_date="2026-12-10")

	def test_no_match_returns_no_rows(self):
		self.make_cheque(cheque_no="X-1")
		self.assertEqual(self.run_report(party="Nobody"), [])

	def test_rows_are_ordered_by_date_then_name(self):
		later = self.make_cheque(cheque_no="ORD-3", cheque_date="2026-12-12")
		first = self.make_cheque(cheque_no="ORD-1", cheque_date="2026-12-10")
		same_day = self.make_cheque(cheque_no="ORD-2", cheque_date="2026-12-10")

		rows = self.run_report()

		self.assertEqual([row.name for row in rows], [*sorted([first.name, same_day.name]), later.name])

	def test_a_user_without_read_permission_is_refused(self):
		self.make_cheque()
		user = make_fenced_user("pdc-report-nobody@example.com", ["Sales User"])
		with as_user(user), self.assertRaises(frappe.PermissionError):
			execute(frappe._dict())
