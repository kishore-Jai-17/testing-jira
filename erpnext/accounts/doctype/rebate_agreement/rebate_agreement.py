# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt


import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import flt, getdate, now, nowdate

from erpnext.accounts.doctype.rebate_agreement.rebate_calculation import get_item_groups


class RebateAgreement(Document):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		from erpnext.accounts.doctype.rebate_slab.rebate_slab import RebateSlab

		company: DF.Link
		cost_center: DF.Link | None
		from_date: DF.Date
		item: DF.Link | None
		item_group: DF.Link | None
		party: DF.DynamicLink
		party_type: DF.Literal["Customer", "Supplier"]
		rebate_account: DF.Link
		slabs: DF.Table[RebateSlab]
		status: DF.Literal["Draft", "Active", "Expired", "Cancelled"]
		to_date: DF.Date
	# end: auto-generated types

	def validate(self):
		self.validate_status_change()
		self.validate_dates()
		self.validate_scope()
		self.validate_accounts()
		self.validate_slabs()
		self.set_expired_status()
		if self.status == "Active":
			self.validate_no_overlap()
		self.validate_against_submitted_settlements()

	def validate_status_change(self):
		"""The status is set by the actions and the expiry rule only: `read_only` does not stop the API."""
		before = self.get_doc_before_save()
		old_status = before.status if before else None

		if not before:
			if self.status != "Draft":
				frappe.throw(_("A new Rebate Agreement must be in Draft status"))
			return

		if self.status == old_status:
			return

		allowed = {("Draft", "Active"), ("Draft", "Cancelled"), ("Active", "Cancelled")}
		expires = (
			old_status == "Active" and self.status == "Expired" and getdate(self.to_date) < getdate(nowdate())
		)
		if (old_status, self.status) not in allowed and not expires:
			frappe.throw(
				_("The status cannot change from {0} to {1}").format(
					frappe.bold(old_status), frappe.bold(self.status)
				)
			)

	def validate_dates(self):
		if getdate(self.to_date) < getdate(self.from_date):
			frappe.throw(_("To Date cannot be before From Date"))

	def validate_scope(self):
		if self.item and self.item_group:
			frappe.throw(_("Set either an Item or an Item Group, not both"))

	def validate_accounts(self):
		if not self.rebate_account:
			return

		account = frappe.get_cached_value(
			"Account", self.rebate_account, ["company", "is_group", "account_currency"], as_dict=True
		)
		if account and (account.company != self.company or account.is_group):
			frappe.throw(
				_("Rebate Account {0} must be a ledger account of company {1}").format(
					frappe.bold(self.rebate_account), frappe.bold(self.company)
				)
			)

		company_currency = frappe.get_cached_value("Company", self.company, "default_currency")
		if account and account.account_currency and account.account_currency != company_currency:
			frappe.throw(
				_("Rebate Account {0} must be in company currency {1}").format(
					frappe.bold(self.rebate_account), company_currency
				)
			)

	def validate_slabs(self):
		if not self.slabs:
			frappe.throw(_("Add at least one rebate slab"))

		previous = None
		for row in self.slabs:
			if flt(row.minimum_amount) < 0:
				frappe.throw(_("Row {0}: Minimum Amount cannot be negative").format(row.idx))

			if flt(row.rebate_percent) <= 0 or flt(row.rebate_percent) > 100:
				frappe.throw(_("Row {0}: Rebate Percent must be above 0 and at most 100").format(row.idx))

			if previous is not None and flt(row.minimum_amount) <= flt(previous.minimum_amount):
				frappe.throw(
					_(
						"Row {0}: Minimum Amount {1} must be higher than the Minimum Amount {2} of row {3}"
					).format(
						row.idx,
						frappe.bold(row.minimum_amount),
						frappe.bold(previous.minimum_amount),
						previous.idx,
					)
				)

			previous = row

	def set_expired_status(self):
		if self.status == "Active" and getdate(self.to_date) < getdate(nowdate()):
			self.status = "Expired"

	def validate_no_overlap(self):
		"""Two Active agreements for one party, company and item scope cannot share a day."""
		agreement = frappe.qb.DocType("Rebate Agreement")
		candidates = (
			frappe.qb.from_(agreement)
			.select(agreement.name, agreement.item, agreement.item_group)
			.for_update()
			.where(agreement.status == "Active")
			.where(agreement.party_type == self.party_type)
			.where(agreement.party == self.party)
			.where(agreement.company == self.company)
			.where(agreement.name != (self.name or ""))
			.where(agreement.from_date <= getdate(self.to_date))
			.where(agreement.to_date >= getdate(self.from_date))
			.orderby(agreement.name)
		).run(as_dict=True)

		for other in candidates:
			if scopes_overlap(self, other):
				frappe.throw(
					_(
						"Active Rebate Agreement {0} already covers this party, company and item in these dates"
					).format(frappe.get_desk_link("Rebate Agreement", other.name)),
					title=_("Overlapping Rebate Agreement"),
				)

	def validate_against_submitted_settlements(self):
		"""A submitted settlement fixes the agreement terms: dates, scope, party, slabs and cancelling."""
		if self.is_new():
			return

		settlement = frappe.qb.DocType("Rebate Settlement")
		submitted = (
			frappe.qb.from_(settlement)
			.select(settlement.name, settlement.from_date, settlement.to_date)
			.where(settlement.agreement == self.name)
			.where(settlement.docstatus == 1)
		).run(as_dict=True)
		if not submitted:
			return

		if self.status == "Cancelled":
			frappe.throw(
				_("Cannot cancel: Rebate Settlement {0} is submitted against this agreement").format(
					frappe.get_desk_link("Rebate Settlement", submitted[0].name)
				)
			)

		for row in submitted:
			if getdate(row.from_date) < getdate(self.from_date) or getdate(row.to_date) > getdate(
				self.to_date
			):
				frappe.throw(
					_("Dates cannot change: submitted Rebate Settlement {0} would fall outside them").format(
						frappe.get_desk_link("Rebate Settlement", row.name)
					)
				)

		before = self.get_doc_before_save()
		if not before:
			return

		fields = ("party_type", "party", "company", "item", "item_group")
		slabs = [(flt(row.minimum_amount), flt(row.rebate_percent)) for row in self.slabs]
		before_slabs = [(flt(row.minimum_amount), flt(row.rebate_percent)) for row in before.slabs]
		if any(self.get(field) != before.get(field) for field in fields) or slabs != before_slabs:
			frappe.throw(
				_(
					"Party, scope and slabs cannot change: a Rebate Settlement is submitted against this agreement"
				)
			)

	@frappe.whitelist()
	def activate(self):
		self.check_permission("write")
		if self.status != "Draft":
			frappe.throw(_("Only a Draft Rebate Agreement can be activated"))

		self.status = "Active"
		self.save()

	@frappe.whitelist()
	def cancel_agreement(self):
		self.check_permission("write")
		if self.status not in ("Draft", "Active"):
			frappe.throw(_("Only a Draft or Active Rebate Agreement can be cancelled"))

		self.status = "Cancelled"
		self.save()


def scopes_overlap(first, second) -> bool:
	"""Whether two agreements (documents or rows with item and item_group) can count the same line."""
	if not (first.item or first.item_group) or not (second.item or second.item_group):
		return True

	if first.item and second.item:
		return first.item == second.item

	if first.item_group and second.item_group:
		first_groups = get_item_groups(first.item_group)
		second_groups = get_item_groups(second.item_group)
		return bool(first_groups & second_groups)

	item, group = (first.item, second.item_group) if first.item else (second.item, first.item_group)
	item_group = frappe.get_cached_value("Item", item, "item_group")
	return item_group in get_item_groups(group)


def set_expired_agreements():
	"""Daily job: Active agreements past their To Date become Expired."""
	agreement = frappe.qb.DocType("Rebate Agreement")
	(
		frappe.qb.update(agreement)
		.set(agreement.status, "Expired")
		.set(agreement.modified, now())
		.where(agreement.status == "Active")
		.where(agreement.to_date < getdate(nowdate()))
	).run()
