# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

"""How much of a Delivery Note item can still be put into a Return Authorization.

All quantities are stock qty, rounded to the precision of the authorization's quantity fields.
"""

import frappe
from frappe.utils import flt

ACTIVE_AUTHORIZATION_STATUS_EXCLUDED = ("Rejected", "Cancelled")


def get_precision() -> int:
	return frappe.get_precision("Return Authorization Item", "requested_qty")


def get_delivery_note_rows(
	delivery_note: str, dn_details: list[str] | None = None, for_update: bool = False
) -> list[frappe._dict]:
	"""Rows of a Delivery Note with their delivered stock qty and the qty returned against them."""
	dn_item = frappe.qb.DocType("Delivery Note Item")
	query = (
		frappe.qb.from_(dn_item)
		.select(
			dn_item.name,
			dn_item.item_code,
			dn_item.item_name,
			dn_item.uom,
			dn_item.stock_uom,
			dn_item.conversion_factor,
			dn_item.stock_qty,
			dn_item.returned_qty,
		)
		.where(dn_item.parent == delivery_note)
		.where(dn_item.parenttype == "Delivery Note")
		.orderby(dn_item.idx, dn_item.name)
	)
	if dn_details is not None:
		query = query.where(dn_item.name.isin(dn_details or [""]))
	if for_update:
		query = query.for_update()

	return query.run(as_dict=True)


def get_authorization_rows(
	dn_details: list[str], exclude_authorization: str | None = None, for_update: bool = False
) -> list[frappe._dict]:
	"""Rows of Return Authorizations (not rejected, not cancelled) that claim qty of the Delivery Note rows."""
	ra = frappe.qb.DocType("Return Authorization")
	ra_item = frappe.qb.DocType("Return Authorization Item")
	query = (
		frappe.qb.from_(ra_item)
		.join(ra)
		.on(ra.name == ra_item.parent)
		.select(
			ra_item.name,
			ra_item.parent,
			ra_item.dn_detail,
			ra_item.requested_qty,
			ra_item.approved_qty,
			ra_item.returned_qty,
			ra.docstatus,
		)
		.where(ra_item.dn_detail.isin(dn_details or [""]))
		.where(ra.docstatus < 2)
		.where(ra.status.notin(ACTIVE_AUTHORIZATION_STATUS_EXCLUDED))
		.orderby(ra_item.name)
	)
	if exclude_authorization:
		query = query.where(ra.name != exclude_authorization)
	if for_update:
		query = query.for_update()

	return query.run(as_dict=True)


def get_returnable_qty_map(
	delivery_note: str,
	dn_details: list[str] | None = None,
	exclude_authorization: str | None = None,
	for_update: bool = False,
) -> dict[str, frappe._dict]:
	"""Per Delivery Note row: delivered, direct_returned, authorized and returnable stock qty.

	- `authorized`: requested qty of other drafts plus approved qty of other submitted authorizations.
	- `direct_returned`: what was returned against the row, minus what was returned through an authorization
	  (that part is already inside the approved qty), so nothing is counted twice.
	- `returnable`: delivered - direct_returned - authorized, never below 0.
	"""
	precision = get_precision()
	dn_rows = get_delivery_note_rows(delivery_note, dn_details, for_update)
	names = [row.name for row in dn_rows]
	result = {}
	for row in dn_rows:
		result[row.name] = frappe._dict(
			row,
			delivered=flt(row.stock_qty, precision),
			direct_returned=flt(row.returned_qty, precision),
			authorized=0.0,
			authorization_returned=0.0,
		)

	for auth_row in get_authorization_rows(names, exclude_authorization, for_update):
		entry = result[auth_row.dn_detail]
		if auth_row.docstatus == 1:
			entry.authorized += flt(auth_row.approved_qty)
			entry.authorization_returned += flt(auth_row.returned_qty)
		else:
			entry.authorized += flt(auth_row.requested_qty)

	for entry in result.values():
		# a return made through an authorization is inside `returned_qty` and inside the approved qty
		entry.direct_returned = max(flt(entry.direct_returned - entry.authorization_returned, precision), 0.0)
		entry.authorized = flt(entry.authorized, precision)
		entry.returnable = max(
			flt(entry.delivered - entry.direct_returned - entry.authorized, precision), 0.0
		)

	return result
