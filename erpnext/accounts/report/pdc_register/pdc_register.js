// Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
// For license information, please see license.txt

frappe.query_reports["PDC Register"] = {
	filters: [
		{
			fieldname: "party",
			label: __("Party"),
			fieldtype: "Data",
		},
		{
			fieldname: "status",
			label: __("Status"),
			fieldtype: "Select",
			options: "\nReceived\nIssued\nDeposited\nCleared\nBounced\nReturned\nCancelled",
		},
		{
			fieldname: "from_date",
			label: __("Cheque Date From"),
			fieldtype: "Date",
		},
		{
			fieldname: "to_date",
			label: __("Cheque Date To"),
			fieldtype: "Date",
		},
	],
};
