# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.desk.doctype.notification_log.notification_log import make_notification_logs
from frappe.model.document import Document
from frappe.utils import flt, formatdate, get_link_to_form, getdate, nowdate

from erpnext.accounts.doctype.bank_clearance.bank_clearance import (
	set_clearance_date,
	validate_clearance_date,
)

RECEIVED = "Received"
ISSUED = "Issued"
DEPOSITED = "Deposited"
CLEARED = "Cleared"
BOUNCED = "Bounced"
RETURNED = "Returned"
CANCELLED = "Cancelled"

# status -> the statuses it may move to. Anything else is rejected on the server.
TRANSITIONS = {
	RECEIVED: (DEPOSITED, RETURNED, CANCELLED),
	ISSUED: (DEPOSITED, RETURNED, CANCELLED),
	DEPOSITED: (CLEARED, BOUNCED),
	CLEARED: (),
	BOUNCED: (),
	RETURNED: (),
	CANCELLED: (),
}

OPEN_STATUSES = (RECEIVED, ISSUED)
PARTY_TYPE = {RECEIVED: "Customer", ISSUED: "Supplier"}
REFERENCE_DOCTYPE = {RECEIVED: "Sales Invoice", ISSUED: "Purchase Invoice"}
PARTY_FIELD = {"Sales Invoice": "customer", "Purchase Invoice": "supplier"}
PAYMENT_TYPE = {RECEIVED: "Receive", ISSUED: "Pay"}


class PostDatedCheque(Document):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		from erpnext.accounts.doctype.post_dated_cheque_reference.post_dated_cheque_reference import (
			PostDatedChequeReference,
		)

		amount: DF.Currency
		bank_account: DF.Link
		bounce_reason: DF.SmallText | None
		cheque_date: DF.Date
		cheque_no: DF.Data
		company: DF.Link
		direction: DF.Literal["Received", "Issued"]
		party: DF.DynamicLink
		party_type: DF.Literal["Customer", "Supplier"]
		payment_entry: DF.Link | None
		references: DF.Table[PostDatedChequeReference]
		status: DF.Literal["Received", "Issued", "Deposited", "Cleared", "Bounced", "Returned", "Cancelled"]
	# end: auto-generated types

	def validate(self):
		self.validate_status_guard()
		if self.flags.in_pdc_action:
			return

		self.cheque_no = (self.cheque_no or "").strip()
		self.validate_amount()
		self.validate_party_type()
		self.validate_bank_account()
		self.validate_unique_cheque_no()
		validate_allocations(self, set_outstanding=True)

	def on_trash(self):
		"""A cheque that was deposited keeps its history: delete would orphan its Payment Entry."""
		if self.payment_entry:
			frappe.throw(
				_("Post Dated Cheque {0} has Payment Entry {1} and cannot be deleted.").format(
					self.name, get_link_to_form("Payment Entry", self.payment_entry)
				),
				title=_("Delete Not Allowed"),
			)

	# ---- save time checks ----

	def validate_status_guard(self):
		"""Status, the Payment Entry link and the bounce reason are set by the actions only."""
		if self.is_new():
			self.status = RECEIVED if self.direction == RECEIVED else ISSUED
			self.payment_entry = None
			self.bounce_reason = None
			return

		before = self.get_doc_before_save()
		if not before or self.flags.in_pdc_action:
			return

		for fieldname in ("status", "payment_entry", "bounce_reason"):
			if (self.get(fieldname) or None) != (before.get(fieldname) or None):
				frappe.throw(
					_("{0} cannot be edited. Use the actions on the cheque.").format(
						_(self.meta.get_label(fieldname))
					),
					title=_("Not Allowed"),
				)

		if before.status not in OPEN_STATUSES:
			frappe.throw(
				_("Post Dated Cheque {0} is {1} and can no longer be edited.").format(
					self.name, _(before.status)
				),
				title=_("Not Allowed"),
			)

	def validate_amount(self):
		if flt(self.amount) <= 0:
			frappe.throw(_("Amount must be greater than zero."), title=_("Invalid Amount"))

	def validate_party_type(self):
		expected = PARTY_TYPE.get(self.direction)
		if self.party_type != expected:
			frappe.throw(
				_("Party Type must be {0} for a cheque {1}.").format(_(expected), _(self.direction).lower()),
				title=_("Invalid Party Type"),
			)

	def validate_bank_account(self):
		bank = frappe.db.get_value(
			"Bank Account",
			self.bank_account,
			["is_company_account", "company", "account", "disabled"],
			as_dict=True,
		)
		if not bank or not bank.is_company_account or bank.company != self.company:
			frappe.throw(
				_("Bank Account {0} must be a company bank account of {1}.").format(
					frappe.bold(self.bank_account), frappe.bold(self.company)
				),
				title=_("Invalid Bank Account"),
			)
		if bank.disabled:
			frappe.throw(_("Bank Account {0} is disabled.").format(frappe.bold(self.bank_account)))
		if not bank.account:
			frappe.throw(
				_("Bank Account {0} has no General Ledger account.").format(frappe.bold(self.bank_account)),
				title=_("Invalid Bank Account"),
			)

	def validate_unique_cheque_no(self):
		existing = frappe.db.get_value(
			self.doctype,
			{
				"bank_account": self.bank_account,
				"cheque_no": self.cheque_no,
				"status": ("!=", CANCELLED),
				"name": ("!=", self.name),
			},
			"name",
		)
		if existing:
			frappe.throw(
				_("Cheque No {0} already exists for Bank Account {1} in {2}.").format(
					frappe.bold(self.cheque_no),
					frappe.bold(self.bank_account),
					get_link_to_form(self.doctype, existing),
				),
				title=_("Duplicate Cheque No"),
			)

	# ---- actions ----

	def begin_action(self, to_status: str):
		"""Check permission, lock the row and check the transition. Returns with a fresh document."""
		self.check_permission("write")
		frappe.db.get_value(self.doctype, self.name, "status", for_update=True)
		self.reload()
		if to_status not in TRANSITIONS.get(self.status, ()):
			frappe.throw(
				_("Post Dated Cheque {0} is {1} and cannot be changed to {2}.").format(
					self.name, _(self.status), _(to_status)
				),
				title=_("Invalid Status Change"),
			)

	def finish_action(self, status: str):
		self.flags.in_pdc_action = True
		try:
			self.status = status
			self.save()
		finally:
			self.flags.in_pdc_action = False

	@frappe.whitelist()
	def deposit(self):
		self.begin_action(DEPOSITED)
		frappe.has_permission("Payment Entry", "create", throw=True)

		if getdate(nowdate()) < getdate(self.cheque_date):
			frappe.throw(
				_("Cheque {0} is dated {1} and cannot be deposited before that date.").format(
					frappe.bold(self.cheque_no), frappe.bold(formatdate(self.cheque_date))
				),
				title=_("Too Early To Deposit"),
			)

		validate_allocations(self)
		pe = self.make_payment_entry()
		pe.insert()
		pe.submit()

		self.payment_entry = pe.name
		self.finish_action(DEPOSITED)
		return pe.name

	@frappe.whitelist()
	def bounce(self, reason: str):
		self.begin_action(BOUNCED)
		reason = (reason or "").strip()
		if not reason:
			frappe.throw(_("Enter the reason the cheque bounced."), title=_("Reason Required"))

		pe = frappe.get_doc("Payment Entry", self.payment_entry)
		pe.flags.in_pdc_action = True
		pe.cancel()

		self.bounce_reason = reason
		self.finish_action(BOUNCED)

	@frappe.whitelist()
	def clear(self, clearance_date: str):
		self.begin_action(CLEARED)
		if not clearance_date:
			frappe.throw(_("Enter the clearance date."), title=_("Clearance Date Required"))

		pe = frappe.get_doc("Payment Entry", self.payment_entry)
		bank_gl_account = frappe.db.get_value("Bank Account", self.bank_account, "account")
		validate_clearance_date(pe, clearance_date, bank_gl_account, cheque_date=self.cheque_date)
		set_clearance_date(pe, clearance_date, self.doctype, self.name, account=bank_gl_account)

		self.finish_action(CLEARED)

	@frappe.whitelist()
	def return_cheque(self):
		self.begin_action(RETURNED)
		self.finish_action(RETURNED)

	@frappe.whitelist()
	def cancel_cheque(self):
		self.begin_action(CANCELLED)
		self.finish_action(CANCELLED)

	def make_payment_entry(self):
		from erpnext.accounts.party import get_party_account

		bank_gl_account = frappe.db.get_value("Bank Account", self.bank_account, "account")
		party_account = get_party_account(self.party_type, self.party, self.company)

		bank_currency = frappe.get_cached_value("Account", bank_gl_account, "account_currency")
		party_currency = frappe.get_cached_value("Account", party_account, "account_currency")
		if bank_currency != party_currency:
			frappe.throw(
				_(
					"Bank account currency {0} differs from the party account currency {1}. Cheques in a foreign currency are not supported."
				).format(bank_currency, party_currency),
				title=_("Currency Mismatch"),
			)

		receive = self.direction == RECEIVED
		pe = frappe.new_doc("Payment Entry")
		pe.payment_type = PAYMENT_TYPE[self.direction]
		pe.company = self.company
		pe.posting_date = nowdate()
		pe.party_type = self.party_type
		pe.party = self.party
		pe.bank_account = self.bank_account
		pe.paid_from = party_account if receive else bank_gl_account
		pe.paid_to = bank_gl_account if receive else party_account
		pe.paid_amount = self.amount
		pe.received_amount = self.amount
		pe.reference_no = self.cheque_no
		pe.reference_date = self.cheque_date
		pe.custom_remarks = 1
		pe.remarks = _("Post Dated Cheque {0}, cheque no {1}").format(self.name, self.cheque_no)

		for row in self.references:
			pe.append(
				"references",
				{
					"reference_doctype": row.reference_doctype,
					"reference_name": row.reference_name,
					"allocated_amount": row.allocated_amount,
				},
			)

		pe.setup_party_account_field()
		pe.set_missing_values()
		pe.set_missing_ref_details()
		pe.set_exchange_rate()
		pe.set_amounts()
		return pe


def get_outstanding_by_voucher(references) -> dict:
	"""Latest `outstanding_amount`, `docstatus` and party of each referenced invoice.

	One query per invoice doctype, whatever the number of references."""
	names_by_doctype = {}
	for row in references:
		names_by_doctype.setdefault(row.reference_doctype, set()).add(row.reference_name)

	result = {}
	for doctype, names in names_by_doctype.items():
		party_field = PARTY_FIELD.get(doctype)
		if not party_field:
			continue
		invoice = frappe.qb.DocType(doctype)
		rows = (
			frappe.qb.from_(invoice)
			.select(
				invoice.name,
				invoice.outstanding_amount,
				invoice.docstatus,
				invoice.company,
				invoice[party_field].as_("party"),
			)
			.where(invoice.name.isin(list(names)))
			.run(as_dict=True)
		)
		for row in rows:
			result[(doctype, row.name)] = row
	return result


def validate_allocations(cheque, set_outstanding=False):
	"""Allocations must be within each invoice's latest outstanding and within the cheque amount."""
	references = cheque.get("references") or []
	if not references:
		return

	reference_doctype = REFERENCE_DOCTYPE.get(cheque.direction)
	latest = get_outstanding_by_voucher(references)
	precision = cheque.precision("amount")
	allocated_by_voucher = {}
	total = 0

	for row in references:
		if row.reference_doctype != reference_doctype:
			frappe.throw(
				_("Row #{0}: Reference Type must be {1} for a cheque {2}.").format(
					row.idx, _(reference_doctype), _(cheque.direction).lower()
				),
				title=_("Invalid Reference"),
			)

		key = (row.reference_doctype, row.reference_name)
		invoice = latest.get(key)
		if not invoice or invoice.docstatus != 1:
			frappe.throw(
				_("Row #{0}: {1} {2} does not exist or is not submitted.").format(
					row.idx, _(row.reference_doctype), frappe.bold(row.reference_name)
				),
				title=_("Invalid Reference"),
			)
		if invoice.company != cheque.company or invoice.party != cheque.party:
			frappe.throw(
				_("Row #{0}: {1} {2} does not belong to {3} of {4}.").format(
					row.idx,
					_(row.reference_doctype),
					frappe.bold(row.reference_name),
					frappe.bold(cheque.party),
					frappe.bold(cheque.company),
				),
				title=_("Invalid Reference"),
			)
		if flt(row.allocated_amount, precision) <= 0:
			frappe.throw(
				_("Row #{0}: Allocated Amount must be greater than zero.").format(row.idx),
				title=_("Invalid Allocation"),
			)

		if set_outstanding:
			row.outstanding_amount = flt(invoice.outstanding_amount, precision)
		allocated_by_voucher[key] = allocated_by_voucher.get(key, 0) + flt(row.allocated_amount)
		total += flt(row.allocated_amount)

	for key, allocated in allocated_by_voucher.items():
		outstanding = flt(latest[key].outstanding_amount, precision)
		if flt(allocated, precision) > outstanding:
			frappe.throw(
				_(
					"Allocated Amount {0} of {1} {2} cannot be greater than its outstanding amount {3}."
				).format(
					frappe.bold(flt(allocated, precision)),
					_(key[0]),
					frappe.bold(key[1]),
					frappe.bold(outstanding),
				),
				title=_("Allocation Exceeds Outstanding"),
			)

	if flt(total, precision) > flt(cheque.amount, precision):
		frappe.throw(
			_("Total allocated amount {0} cannot be greater than the cheque amount {1}.").format(
				frappe.bold(flt(total, precision)), frappe.bold(flt(cheque.amount, precision))
			),
			title=_("Allocation Exceeds Cheque Amount"),
		)


def validate_payment_entry_cancel(doc, method=None):
	"""doc_event `before_cancel` on Payment Entry: a deposited cheque's Payment Entry is cancelled with Bounce."""
	if doc.flags.in_pdc_action:
		return

	cheque = frappe.db.get_value(
		"Post Dated Cheque", {"payment_entry": doc.name, "status": ("in", (DEPOSITED, CLEARED))}, "name"
	)
	if cheque:
		frappe.throw(
			_(
				"Payment Entry {0} belongs to Post Dated Cheque {1}. Use Bounce on the cheque to cancel it."
			).format(doc.name, get_link_to_form("Post Dated Cheque", cheque)),
			title=_("Cancel Not Allowed"),
		)


def get_accounts_users() -> list[str]:
	has_role = frappe.qb.DocType("Has Role")
	user = frappe.qb.DocType("User")
	return (
		frappe.qb.from_(has_role)
		.inner_join(user)
		.on(user.name == has_role.parent)
		.select(user.name)
		.distinct()
		.where((has_role.role == "Accounts User") & (has_role.parenttype == "User") & (user.enabled == 1))
		.run(pluck="name")
	)


def notify_due_cheques():
	"""Daily job: tell Accounts Users about undeposited cheques due today or earlier."""
	today = getdate(nowdate())
	cheque = frappe.qb.DocType("Post Dated Cheque")
	cheques = (
		frappe.qb.from_(cheque)
		.select(
			cheque.name,
			cheque.direction,
			cheque.party,
			cheque.cheque_no,
			cheque.cheque_date,
			cheque.amount,
			cheque.company,
		)
		.where(cheque.status.isin(OPEN_STATUSES) & (cheque.cheque_date <= today))
		.orderby(cheque.cheque_date)
		.orderby(cheque.name)
		.run(as_dict=True)
	)
	if not cheques:
		return

	users = get_accounts_users()
	if not users:
		return

	rows = "".join(
		"<tr><td>{}</td><td>{}</td><td>{}</td><td>{}</td><td>{}</td></tr>".format(
			frappe.utils.escape_html(_(row.direction)),
			frappe.utils.escape_html(row.party),
			frappe.utils.escape_html(row.cheque_no),
			formatdate(row.cheque_date),
			frappe.utils.fmt_money(
				row.amount, currency=frappe.get_cached_value("Company", row.company, "default_currency")
			),
		)
		for row in cheques
	)
	headers = "".join(
		f"<th>{h}</th>" for h in (_("Direction"), _("Party"), _("Cheque No"), _("Cheque Date"), _("Amount"))
	)
	subject = _("Post dated cheques due on or before {0}").format(formatdate(today))
	try:
		make_notification_logs(
			{
				"type": "Alert",
				"subject": subject,
				"email_content": f"<table><thead><tr>{headers}</tr></thead><tbody>{rows}</tbody></table>",
				"document_type": "Post Dated Cheque",
				"link": "/desk/post-dated-cheque",
				"dedupe_on": ["subject"],
			},
			users,
		)
	except Exception:
		frappe.log_error(title=_("Post Dated Cheque due notification failed"))
