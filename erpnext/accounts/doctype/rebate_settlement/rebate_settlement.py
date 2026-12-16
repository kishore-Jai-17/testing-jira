# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt


import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import flt, getdate

from erpnext.accounts.doctype.rebate_agreement.rebate_calculation import (
	calculate_rebate,
	get_qualifying_lines,
)
from erpnext.accounts.party import get_party_account, get_party_account_currency


class RebateSettlement(Document):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		from erpnext.accounts.doctype.rebate_settlement_invoice_line.rebate_settlement_invoice_line import (
			RebateSettlementInvoiceLine,
		)

		agreement: DF.Link
		amended_from: DF.Link | None
		company: DF.Link | None
		from_date: DF.Date
		journal_entry: DF.Link | None
		lines: DF.Table[RebateSettlementInvoiceLine]
		party: DF.DynamicLink | None
		party_type: DF.Literal["Customer", "Supplier"]
		posting_date: DF.Date
		rebate_amount: DF.Currency
		rebate_percent: DF.Percent
		to_date: DF.Date
		total_amount: DF.Currency
	# end: auto-generated types

	def validate(self):
		self.set_agreement_details()
		self.validate_agreement_status()
		self.validate_period()
		if self.docstatus == 0:
			self.set_lines_and_totals()
		self.validate_lines_not_settled()
		self.validate_journal_entry_link()

	def before_submit(self):
		self.validate_lines_unchanged()
		# The totals sent with a submit request are never trusted: work them out again
		self.set_totals()
		if flt(self.rebate_amount) <= 0:
			frappe.throw(_("Rebate amount must be greater than zero"))

		self.lock_party_agreements()
		self.validate_lines_not_settled(for_update=True)
		self.validate_account_currency()

	def on_submit(self):
		self.make_journal_entry()

	def on_cancel(self):
		self.cancel_journal_entry()

	def get_agreement(self):
		if not hasattr(self, "_agreement"):
			self._agreement = frappe.get_doc("Rebate Agreement", self.agreement)
		return self._agreement

	def set_agreement_details(self):
		agreement = self.get_agreement()
		self.party_type = agreement.party_type
		self.party = agreement.party
		self.company = agreement.company

	def validate_agreement_status(self):
		status = self.get_agreement().status
		if status not in ("Active", "Expired"):
			frappe.throw(
				_("Rebate Agreement {0} is {1}: a settlement needs an Active or Expired agreement").format(
					frappe.bold(self.agreement), frappe.bold(status)
				)
			)

	def validate_period(self):
		agreement = self.get_agreement()
		if getdate(self.to_date) < getdate(self.from_date):
			frappe.throw(_("Period To cannot be before Period From"))

		if getdate(self.from_date) < getdate(agreement.from_date) or getdate(self.to_date) > getdate(
			agreement.to_date
		):
			frappe.throw(
				_("The period {0} to {1} must lie within the agreement dates {2} to {3}").format(
					frappe.format(self.from_date, "Date"),
					frappe.format(self.to_date, "Date"),
					frappe.format(agreement.from_date, "Date"),
					frappe.format(agreement.to_date, "Date"),
				)
			)

	def get_fresh_lines(self) -> list:
		return get_qualifying_lines(self.get_agreement(), self.from_date, self.to_date)

	def set_lines_and_totals(self, lines: list | None = None):
		"""Reload the lines and recompute the rebate: client values are never trusted."""
		lines = self.get_fresh_lines() if lines is None else lines

		self.set("lines", [])
		for line in lines:
			self.append(
				"lines",
				{
					"invoice_doctype": line.invoice_doctype,
					"invoice": line.invoice,
					"invoice_item": line.invoice_item,
					"posting_date": line.posting_date,
					"item_code": line.item_code,
					"item_group": line.item_group,
					"net_amount": line.net_amount,
					"is_return": line.is_return,
				},
			)

		self.set_totals()

	def set_totals(self):
		net_precision = self.precision("net_amount", "lines")
		self.total_amount = flt(
			sum(flt(line.net_amount, net_precision) for line in self.lines), self.precision("total_amount")
		)

		result = calculate_rebate(
			self.get_agreement().slabs, self.total_amount, self.precision("rebate_amount")
		)
		self.rebate_percent = result.percent
		self.rebate_amount = result.amount

	@frappe.whitelist()
	def get_invoice_lines(self):
		"""Load the qualifying invoice lines of the period and work out the rebate."""
		frappe.has_permission("Rebate Agreement", "read", self.agreement, throw=True)
		self.check_permission("write")
		if self.docstatus != 0:
			frappe.throw(_("Invoice lines can be loaded only into a draft Rebate Settlement"))

		self.set_agreement_details()
		self.validate_period()
		self.set_lines_and_totals()
		return self

	def validate_lines_not_settled(self, for_update: bool = False):
		"""An invoice line can sit in only one submitted settlement.

		At submit the read locks, so it sees settlements committed after this transaction began.
		"""
		if not self.lines:
			return

		line = frappe.qb.DocType("Rebate Settlement Invoice Line")
		settlement = frappe.qb.DocType("Rebate Settlement")

		rows = (
			frappe.qb.from_(line)
			.inner_join(settlement)
			.on(line.parent == settlement.name)
			.select(line.invoice_doctype, line.invoice, line.invoice_item, settlement.name.as_("settlement"))
			.where(settlement.docstatus == 1)
			.where(settlement.name != (self.name or ""))
			.where(line.parenttype == "Rebate Settlement")
			.where(line.invoice_item.isin([row.invoice_item for row in self.lines]))
		)
		if for_update:
			rows = rows.for_update()
		rows = rows.run(as_dict=True)

		settled = {(row.invoice_doctype, row.invoice_item): row for row in rows}
		for row in self.lines:
			existing = settled.get((row.invoice_doctype, row.invoice_item))
			if existing:
				frappe.throw(
					_("Row {0}: {1} {2} is already settled in {3}").format(
						row.idx,
						row.invoice_doctype,
						frappe.bold(row.invoice),
						frappe.get_desk_link("Rebate Settlement", existing.settlement),
					),
					title=_("Invoice Line Already Settled"),
				)

	def validate_lines_unchanged(self):
		"""Between save and submit the invoices may have changed: recompute and compare."""
		fresh = self.get_fresh_lines()
		precision = self.precision("net_amount", "lines")

		current = sorted(
			(row.invoice_doctype, row.invoice_item, flt(row.net_amount, precision)) for row in self.lines
		)
		latest = sorted(
			(row.invoice_doctype, row.invoice_item, flt(row.net_amount, precision)) for row in fresh
		)
		if current != latest:
			frappe.throw(
				_(
					"The invoice lines have changed since this settlement was saved. Reload the lines and save again."
				)
			)

	def lock_party_agreements(self):
		"""Serialise concurrent submits for one party and company before the line-once check."""
		agreement = frappe.qb.DocType("Rebate Agreement")
		(
			frappe.qb.from_(agreement)
			.select(agreement.name)
			.where(agreement.party_type == self.party_type)
			.where(agreement.party == self.party)
			.where(agreement.company == self.company)
			.orderby(agreement.name)
			.for_update()
		).run()

	def validate_account_currency(self):
		company_currency = frappe.get_cached_value("Company", self.company, "default_currency")
		party_currency = get_party_account_currency(self.party_type, self.party, self.company)
		if party_currency != company_currency:
			frappe.throw(
				_("The account of {0} is in {1}: only company currency {2} is supported").format(
					frappe.bold(self.party), party_currency, company_currency
				)
			)

	def validate_journal_entry_link(self):
		if self.journal_entry and self.docstatus == 0:
			frappe.throw(_("A draft Rebate Settlement cannot be linked to a Journal Entry"))

	def make_journal_entry(self):
		agreement = self.get_agreement()
		party_account = get_party_account(self.party_type, self.party, self.company)
		cost_center = agreement.cost_center or frappe.get_cached_value("Company", self.company, "cost_center")
		amount = flt(self.rebate_amount)

		rebate_row = {
			"account": agreement.rebate_account,
			"cost_center": cost_center,
		}
		party_row = {
			"account": party_account,
			"party_type": self.party_type,
			"party": self.party,
		}

		if self.party_type == "Customer":
			rebate_row["debit_in_account_currency"] = amount
			party_row["credit_in_account_currency"] = amount
			accounts = [rebate_row, party_row]
		else:
			party_row["debit_in_account_currency"] = amount
			rebate_row["credit_in_account_currency"] = amount
			accounts = [party_row, rebate_row]

		journal_entry = frappe.get_doc(
			{
				"doctype": "Journal Entry",
				"voucher_type": "Journal Entry",
				"company": self.company,
				"posting_date": self.posting_date,
				"user_remark": _("Rebate Settlement {0} for {1} {2}").format(
					self.name, self.party_type, self.party
				),
				"accounts": accounts,
			}
		)
		journal_entry.insert()
		journal_entry.submit()

		self.db_set("journal_entry", journal_entry.name)

	def cancel_journal_entry(self):
		if not self.journal_entry:
			return

		journal_entry = frappe.get_doc("Journal Entry", self.journal_entry)
		if journal_entry.docstatus == 1:
			# The settlement links to the entry; without this the link check would block the cancel
			journal_entry.ignore_linked_doctypes = ("Rebate Settlement",)
			journal_entry.cancel()
