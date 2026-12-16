# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import flt

from erpnext.controllers.sales_and_purchase_return import make_return_doc, set_qty_left_to_return
from erpnext.selling.doctype.return_authorization.return_authorization import (
	RETURNABLE_STATUSES,
	ReturnAuthorizationStatusError,
)
from erpnext.selling.doctype.return_authorization.services.returnable_qty import get_precision


@frappe.whitelist()
def make_return_delivery_note(source_name: str, target_doc: str | dict | Document | None = None):
	"""A draft return Delivery Note with the rows and the qty still approved on a Return Authorization."""
	authorization = frappe.get_doc("Return Authorization", source_name)
	authorization.check_permission("read")
	frappe.has_permission("Delivery Note", "create", throw=True)

	if authorization.docstatus != 1 or authorization.status not in RETURNABLE_STATUSES:
		frappe.throw(
			_(
				"Return Authorization {0} is {1}; only Approved or Partly Returned authorizations can be returned against"
			).format(authorization.name, authorization.status),
			ReturnAuthorizationStatusError,
		)

	precision = get_precision()
	remaining = {
		row.dn_detail: (row.name, flt(flt(row.approved_qty) - flt(row.returned_qty), precision))
		for row in authorization.items
	}

	doc = make_return_doc("Delivery Note", authorization.delivery_note, target_doc)

	kept = []
	for item in doc.items:
		row_name, qty_left = remaining.get(item.dn_detail, (None, 0))
		if not row_name or qty_left <= 0:
			continue

		set_qty_left_to_return(item, {"qty": qty_left})
		item.stock_qty = -qty_left
		item.return_authorization_item = row_name
		kept.append(item)

	if not kept:
		frappe.throw(_("Nothing is left to return on Return Authorization {0}").format(authorization.name))

	doc.items = []
	for idx, item in enumerate(kept, start=1):
		item.idx = idx
		doc.append("items", item)

	doc.return_authorization = authorization.name
	doc.run_method("calculate_taxes_and_totals")
	return doc
