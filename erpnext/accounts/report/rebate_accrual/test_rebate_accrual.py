# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt

import frappe
from frappe.utils import add_days, today

from erpnext.accounts.doctype.rebate_settlement.test_rebate_settlement import (
	AGREEMENT_FROM,
	AGREEMENT_TO,
	MID,
	PERIOD_FROM,
	PERIOD_TO,
	RebateTestCase,
	sales_invoice,
)
from erpnext.accounts.report.rebate_accrual.rebate_accrual import execute


class TestRebateAccrual(RebateTestCase):
	def run_report(self, **filters):
		filters.setdefault("company", "_Test Company")
		return execute(filters)[1]

	def row_for(self, agreement, **filters):
		rows = [row for row in self.run_report(**filters) if row["agreement"] == agreement.name]
		self.assertEqual(len(rows), 1)
		return rows[0]

	def test_earned_settled_and_pending_match_the_settlements(self):
		# AC-16
		agreement = self.make_agreement()
		sales_invoice(self.customer, add_days(PERIOD_FROM, 1), 30000, self.item)
		sales_invoice(self.customer, MID, 30000, self.item)

		row = self.row_for(agreement)
		self.assertEqual((row["earned"], row["settled"], row["pending"]), (1800, 0, 1800))

		# settle the first invoice only, then settle and cancel the second
		first = self.make_settlement(agreement, PERIOD_FROM, add_days(PERIOD_FROM, 5), submit=True)
		self.assertEqual(first.rebate_amount, 600)  # 30,000 at 2%
		cancelled = self.make_settlement(agreement, add_days(PERIOD_FROM, 6), PERIOD_TO, submit=True)
		cancelled.cancel()

		row = self.row_for(agreement)
		self.assertEqual((row["earned"], row["settled"], row["pending"]), (1800, 600, 1200))

	def test_pending_drops_to_zero_after_full_settlement(self):
		# AC-16
		agreement = self.make_agreement()
		sales_invoice(self.customer, MID, 60000, self.item)

		settlement = self.make_settlement(agreement, AGREEMENT_FROM, AGREEMENT_TO, submit=True)
		row = self.row_for(agreement)
		self.assertEqual(row["earned"], settlement.rebate_amount)
		self.assertEqual(row["settled"], settlement.rebate_amount)
		self.assertEqual(row["pending"], 0)

		settlement.cancel()
		row = self.row_for(agreement)
		self.assertEqual((row["settled"], row["pending"]), (0, row["earned"]))

	def test_filters(self):
		# AC-16
		customer_agreement = self.make_agreement()
		supplier_agreement = self.make_agreement(party_type="Supplier", party=self.supplier)

		names = {row["agreement"] for row in self.run_report()}
		self.assertTrue({customer_agreement.name, supplier_agreement.name} <= names)

		names = {row["agreement"] for row in self.run_report(party_type="Supplier")}
		self.assertIn(supplier_agreement.name, names)
		self.assertNotIn(customer_agreement.name, names)

		names = {row["agreement"] for row in self.run_report(party=self.customer)}
		self.assertIn(customer_agreement.name, names)
		self.assertNotIn(supplier_agreement.name, names)

		names = {row["agreement"] for row in self.run_report(from_date=add_days(today(), 200))}
		self.assertNotIn(customer_agreement.name, names)

	def test_draft_and_cancelled_agreements_are_not_listed(self):
		# AC-16
		draft = self.make_agreement(activate=False)
		cancelled = self.make_agreement(activate=False)
		cancelled.cancel_agreement()

		names = {row["agreement"] for row in self.run_report()}
		self.assertNotIn(draft.name, names)
		self.assertNotIn(cancelled.name, names)

	def test_company_is_required(self):
		# AC-16
		self.assertRaises(frappe.ValidationError, execute, {})

	def test_report_roles(self):
		# AC-18
		roles = {row.role for row in frappe.get_doc("Report", "Rebate Accrual").roles}
		self.assertEqual(roles, {"Accounts User", "Accounts Manager"})
