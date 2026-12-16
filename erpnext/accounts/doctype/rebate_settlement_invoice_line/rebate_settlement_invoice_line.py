# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

from frappe.model.document import Document


class RebateSettlementInvoiceLine(Document):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		invoice: DF.DynamicLink
		invoice_doctype: DF.Link
		invoice_item: DF.Data
		is_return: DF.Check
		item_code: DF.Link | None
		item_group: DF.Link | None
		net_amount: DF.Currency
		parent: DF.Data
		parentfield: DF.Data
		parenttype: DF.Data
		posting_date: DF.Date | None
	# end: auto-generated types

	pass
