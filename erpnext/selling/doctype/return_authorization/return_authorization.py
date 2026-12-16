# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import cint, escape_html, flt

from erpnext.selling.doctype.return_authorization.services.returnable_qty import (
	get_precision,
	get_returnable_qty_map,
)

APPROVER_ROLE = "Sales Manager"
RETURNABLE_STATUSES = ("Approved", "Partly Returned")


class ReturnAuthorizationQtyError(frappe.ValidationError):
	pass


class ReturnAuthorizationStatusError(frappe.ValidationError):
	pass


class ReturnAuthorization(Document):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		from erpnext.selling.doctype.return_authorization_item.return_authorization_item import (
			ReturnAuthorizationItem,
		)

		amended_from: DF.Link | None
		company: DF.Link
		customer: DF.Link
		customer_name: DF.Data | None
		delivery_note: DF.Link
		items: DF.Table[ReturnAuthorizationItem]
		naming_series: DF.Literal["RMA-.YYYY.-"]
		reason: DF.SmallText
		status: DF.Literal["Draft", "Approved", "Rejected", "Partly Returned", "Completed", "Cancelled"]
		transaction_date: DF.Date
	# end: auto-generated types

	def validate(self):
		self.validate_status_is_editable()
		if not self.flags.rejecting:
			# a rejection frees its qty, so it must work even when the qty has been used up since
			self.validate_delivery_note()
			self.validate_rows()
		self.reset_approved_qty_without_permission()
		self.set_status()

	def reset_approved_qty_without_permission(self):
		"""Frappe does not reset permission level 1 child fields on a new document, so do it here."""
		if (
			not self.is_new()
			or self.flags.ignore_permissions
			or frappe.session.user == "Administrator"
			or 1 in self.get_permlevel_access()
		):
			return

		for row in self.items:
			row.approved_qty = 0

	def validate_delivery_note(self):
		frappe.has_permission("Delivery Note", "read", self.delivery_note, throw=True)
		dn = frappe.db.get_value(
			"Delivery Note",
			self.delivery_note,
			["docstatus", "is_return", "customer", "company"],
			as_dict=True,
		)
		if not dn or dn.docstatus != 1:
			frappe.throw(
				_("Delivery Note {0} must be submitted").format(frappe.bold(self.delivery_note)),
				title=_("Invalid Delivery Note"),
			)

		if dn.is_return:
			frappe.throw(
				_("Delivery Note {0} is a return and cannot be returned again").format(
					frappe.bold(self.delivery_note)
				),
				title=_("Invalid Delivery Note"),
			)

		# customer and company always follow the Delivery Note
		self.customer = dn.customer
		self.company = dn.company

	def validate_status_is_editable(self):
		if self.is_new() or self.docstatus != 0:
			return

		if frappe.db.get_value(self.doctype, self.name, "status") == "Rejected":
			frappe.throw(
				_("A rejected Return Authorization cannot be changed"), ReturnAuthorizationStatusError
			)

	def validate_rows(self):
		if not self.items:
			frappe.throw(_("Add at least one item to the Return Authorization"))

		precision = get_precision()
		seen = set()
		dn_rows = {
			d.name: d
			for d in frappe.get_all(
				"Delivery Note Item",
				filters={"parent": self.delivery_note, "parenttype": "Delivery Note"},
				fields=[
					"name",
					"item_code",
					"item_name",
					"uom",
					"stock_uom",
					"conversion_factor",
					"stock_qty",
				],
			)
		}
		# lock the Delivery Note rows first so two requests for the same rows queue up
		returnable = get_returnable_qty_map(
			self.delivery_note,
			[row.dn_detail for row in self.items],
			exclude_authorization=self.name,
			for_update=True,
		)

		for row in self.items:
			source = dn_rows.get(row.dn_detail)
			if not source:
				frappe.throw(
					_("Row {0}: {1} is not an item of Delivery Note {2}").format(
						row.idx,
						frappe.bold(escape_html(row.dn_detail or row.item_code or "")),
						self.delivery_note,
					)
				)

			if row.dn_detail in seen:
				frappe.throw(
					_("Row {0}: this Delivery Note item is already on the authorization").format(row.idx)
				)
			seen.add(row.dn_detail)

			for fieldname in ("item_code", "item_name", "uom", "stock_uom", "conversion_factor"):
				row.set(fieldname, source.get(fieldname))
			row.delivered_qty = flt(source.stock_qty, precision)

			row.requested_qty = flt(row.requested_qty, precision)
			if row.requested_qty <= 0:
				frappe.throw(
					_("Requested qty must be greater than 0 for row {0}").format(row.idx),
					ReturnAuthorizationQtyError,
				)

			available = returnable[row.dn_detail].returnable
			if row.requested_qty > available:
				frappe.throw(
					_("Requested qty {0} exceeds the returnable qty {1} for row {2}").format(
						row.requested_qty, available, row.idx
					),
					ReturnAuthorizationQtyError,
				)

	def set_status(self):
		if self.docstatus == 2:
			self.status = "Cancelled"
		elif self.docstatus == 0:
			# only `reject()` may set Rejected: a save through the API cannot skip the approver check
			self.status = "Rejected" if self.flags.rejecting else "Draft"

	def before_submit(self):
		frappe.only_for(APPROVER_ROLE)

		if self.status != "Draft":
			frappe.throw(
				_("Only a Draft Return Authorization can be approved"), ReturnAuthorizationStatusError
			)

		precision = get_precision()
		total_approved = 0.0
		for row in self.items:
			row.approved_qty = flt(row.approved_qty, precision)
			if row.approved_qty < 0:
				frappe.throw(
					_("Approved qty cannot be negative for row {0}").format(row.idx),
					ReturnAuthorizationQtyError,
				)
			if row.approved_qty > flt(row.requested_qty, precision):
				frappe.throw(
					_("Approved qty cannot exceed requested qty (row {0})").format(row.idx),
					ReturnAuthorizationQtyError,
				)
			total_approved += row.approved_qty

		if total_approved <= 0:
			frappe.throw(_("Approve at least one row, or reject the request"), ReturnAuthorizationQtyError)

		# re-check under a lock: other authorizations may have claimed qty since this one was saved
		returnable = get_returnable_qty_map(
			self.delivery_note,
			[row.dn_detail for row in self.items],
			exclude_authorization=self.name,
			for_update=True,
		)
		for row in self.items:
			available = returnable[row.dn_detail].returnable
			if row.approved_qty > available:
				frappe.throw(
					_("Approved qty {0} exceeds the returnable qty {1} for row {2}").format(
						row.approved_qty, available, row.idx
					),
					ReturnAuthorizationQtyError,
				)
			row.returned_qty = 0

		self.status = "Approved"

	def before_cancel(self):
		if frappe.db.exists(
			"Delivery Note", {"return_authorization": self.name, "docstatus": 1, "is_return": 1}
		):
			frappe.throw(
				_("Cancel the linked return Delivery Notes first"),
				title=_("Cannot Cancel Return Authorization"),
			)

	def on_cancel(self):
		self.db_set("status", "Cancelled")

	@frappe.whitelist(methods=["POST"])
	def approve(self):
		"""Approve the request: submit it with the approved qty entered on its rows."""
		frappe.only_for(APPROVER_ROLE)
		self.check_permission("submit")
		self.submit()

	@frappe.whitelist(methods=["POST"])
	def reject(self):
		"""Reject a Draft request. It stays a draft and can no longer be returned against."""
		frappe.only_for(APPROVER_ROLE)
		self.check_permission("write")

		if self.docstatus != 0 or self.status != "Draft":
			frappe.throw(
				_("Only a Draft Return Authorization can be rejected"), ReturnAuthorizationStatusError
			)

		self.flags.rejecting = True
		self.save()


@frappe.whitelist()
def get_returnable_items(delivery_note: str) -> list[dict]:
	"""Rows of a Delivery Note with the qty still open for a Return Authorization."""
	frappe.has_permission("Delivery Note", "read", delivery_note, throw=True)

	dn = frappe.db.get_value(
		"Delivery Note", delivery_note, ["docstatus", "is_return", "customer", "company"], as_dict=True
	)
	if not dn or dn.docstatus != 1 or cint(dn.is_return):
		frappe.throw(
			_("Delivery Note {0} must be submitted and cannot be a return").format(frappe.bold(delivery_note))
		)

	rows = []
	for dn_detail, entry in get_returnable_qty_map(delivery_note).items():
		if entry.returnable <= 0:
			continue
		rows.append(
			{
				"dn_detail": dn_detail,
				"item_code": entry.item_code,
				"item_name": entry.item_name,
				"uom": entry.uom,
				"stock_uom": entry.stock_uom,
				"conversion_factor": entry.conversion_factor,
				"delivered_qty": entry.delivered,
				"returnable_qty": entry.returnable,
			}
		)
	return rows
