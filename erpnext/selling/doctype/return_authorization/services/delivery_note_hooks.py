# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

"""`doc_events` of Delivery Note that tie a return to its Return Authorization.

Frappe runs these after the controller's own method, so after `status_updater`. Checks that must stop a
posting sit in `validate` and `before_submit`; `on_submit` and `on_cancel` only recompute from the
submitted return rows, so the result is the same whatever order events ran in.
"""

import frappe
from frappe import _
from frappe.utils import cint, flt

from erpnext.controllers.sales_and_purchase_return import StockOverReturnError
from erpnext.selling.doctype.return_authorization.return_authorization import (
	RETURNABLE_STATUSES,
	ReturnAuthorizationStatusError,
)
from erpnext.selling.doctype.return_authorization.services.returnable_qty import get_precision


def is_linked_return(doc) -> bool:
	"""In memory only, so that an ordinary Delivery Note costs no query."""
	if not cint(doc.get("is_return")):
		return False

	return bool(doc.get("return_authorization")) or any(
		row.get("return_authorization_item") for row in doc.get("items") or []
	)


def get_status(approved_total: float, returned_total: float, precision: int) -> str:
	"""Status of a submitted authorization from its total approved and total returned qty."""
	approved_total = flt(approved_total, precision)
	returned_total = flt(returned_total, precision)
	if returned_total <= 0:
		return "Approved"
	if returned_total < approved_total:
		return "Partly Returned"
	return "Completed"


def get_return_stock_qty(row) -> float:
	return abs(flt(row.qty) * flt(row.conversion_factor or 1))


def validate_return_authorization(doc, method=None):
	"""`validate`: the authorization must allow a return, and the rows must belong to it and fit its remainder."""
	if is_linked_return(doc):
		check_return_against_authorization(doc, for_update=False)


def validate_return_authorization_locked(doc, method=None):
	"""`before_submit`: the same checks again, with the authorization rows locked."""
	if is_linked_return(doc):
		check_return_against_authorization(doc, for_update=True)


def check_return_against_authorization(doc, for_update: bool):
	if not doc.get("return_authorization"):
		frappe.throw(
			_("Return Delivery Note rows are linked to a Return Authorization, but the return is not"),
			ReturnAuthorizationStatusError,
		)

	auth = get_authorization_header(doc.return_authorization, for_update)
	if not auth or auth.docstatus != 1 or auth.status not in RETURNABLE_STATUSES:
		frappe.throw(
			_(
				"Return Authorization {0} is {1}; only Approved or Partly Returned authorizations can be returned against"
			).format(doc.return_authorization, auth.status if auth else _("missing")),
			ReturnAuthorizationStatusError,
		)

	if auth.delivery_note != doc.return_against:
		frappe.throw(
			_("Return Authorization {0} is for Delivery Note {1}, not {2}").format(
				doc.return_authorization, auth.delivery_note, doc.return_against
			)
		)

	if auth.customer != doc.customer:
		frappe.throw(
			_("Return Authorization {0} is for customer {1}, not {2}").format(
				doc.return_authorization, auth.customer, doc.customer
			)
		)

	auth_rows = {row.name: row for row in get_authorization_item_rows(doc.return_authorization, for_update)}
	precision = get_precision()
	qty_by_row = {}
	for row in doc.items:
		name = row.get("return_authorization_item")
		if not name or name not in auth_rows:
			frappe.throw(
				_("Row {0}: {1} is not on Return Authorization {2}").format(
					row.idx, frappe.bold(row.item_code), doc.return_authorization
				)
			)

		if name in qty_by_row:
			frappe.throw(
				_("Row {0}: {1} is on this return more than once").format(row.idx, frappe.bold(row.item_code))
			)

		if row.dn_detail != auth_rows[name].dn_detail:
			frappe.throw(
				_("Row {0}: {1} is not the Delivery Note item the authorization was given for").format(
					row.idx, frappe.bold(row.item_code)
				)
			)

		qty_by_row[name] = (row, flt(get_return_stock_qty(row), precision))

	for name, (row, qty) in qty_by_row.items():
		auth_row = auth_rows[name]
		# the stored returned qty counts submitted returns only, so this return is not in it yet
		remaining = flt(flt(auth_row.approved_qty) - flt(auth_row.returned_qty), precision)
		if qty > remaining:
			frappe.throw(
				_("Return qty {0} exceeds the remaining approved qty {1} for {2}").format(
					qty, max(remaining, 0), frappe.bold(row.item_code)
				),
				StockOverReturnError,
			)


def lock_return_authorization(doc, method=None):
	"""`before_cancel`: queue concurrent cancels of returns of one authorization behind each other."""
	if is_linked_return(doc) and doc.get("return_authorization"):
		get_authorization_item_rows(doc.return_authorization, for_update=True)


def update_return_authorization(doc, method=None):
	"""`on_submit` and `on_cancel`: set the returned qty and the status from the submitted returns."""
	if not is_linked_return(doc) or not doc.get("return_authorization"):
		return

	name = doc.return_authorization
	precision = get_precision()
	# a locking read sees the latest committed returns, not the snapshot of this transaction
	auth_rows = get_authorization_item_rows(name, for_update=True)
	if not auth_rows:
		return

	returned = get_returned_qty_by_row(name)
	updates = {}
	approved_total = returned_total = 0.0
	for row in auth_rows:
		returned_qty = flt(returned.get(row.name), precision)
		approved_total += flt(row.approved_qty)
		returned_total += returned_qty
		if returned_qty != flt(row.returned_qty, precision):
			updates[row.name] = {"returned_qty": returned_qty}

	frappe.db.bulk_update("Return Authorization Item", updates)
	frappe.db.set_value(
		"Return Authorization",
		name,
		"status",
		get_status(approved_total, returned_total, precision),
		update_modified=False,
	)


def get_authorization_header(name: str, for_update: bool = False):
	ra = frappe.qb.DocType("Return Authorization")
	query = (
		frappe.qb.from_(ra)
		.select(ra.name, ra.docstatus, ra.status, ra.delivery_note, ra.customer)
		.where(ra.name == name)
	)
	if for_update:
		query = query.for_update()

	result = query.run(as_dict=True)
	return result[0] if result else None


def get_authorization_item_rows(name: str, for_update: bool = False):
	ra_item = frappe.qb.DocType("Return Authorization Item")
	query = (
		frappe.qb.from_(ra_item)
		.select(ra_item.name, ra_item.dn_detail, ra_item.approved_qty, ra_item.returned_qty)
		.where(ra_item.parent == name)
		.where(ra_item.parenttype == "Return Authorization")
		.orderby(ra_item.idx)
	)
	if for_update:
		query = query.for_update()

	return query.run(as_dict=True)


def get_returned_qty_by_row(name: str) -> dict[str, float]:
	"""Stock qty on submitted return Delivery Notes of an authorization, per authorization row.

	A locking read, so it sees returns committed by a concurrent session. It is summed here, as
	PostgreSQL does not allow FOR UPDATE with GROUP BY.
	"""
	dn = frappe.qb.DocType("Delivery Note")
	dn_item = frappe.qb.DocType("Delivery Note Item")
	rows = (
		frappe.qb.from_(dn_item)
		.join(dn)
		.on(dn.name == dn_item.parent)
		.select(dn_item.return_authorization_item, dn_item.qty, dn_item.conversion_factor)
		.where(dn.return_authorization == name)
		.where(dn.is_return == 1)
		.where(dn.docstatus == 1)
		.where(dn_item.return_authorization_item.isnotnull())
		.for_update()
		.run()
	)
	result = {}
	for row_name, qty, conversion_factor in rows:
		result[row_name] = result.get(row_name, 0.0) + abs(flt(qty)) * flt(conversion_factor or 1)

	return result
