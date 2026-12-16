// Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
// For license information, please see license.txt

frappe.ui.form.on("Return Authorization", {
	setup(frm) {
		frm.set_query("delivery_note", () => ({
			filters: { docstatus: 1, is_return: 0 },
		}));
	},

	refresh(frm) {
		frm.trigger("set_status_indicator");

		if (frm.doc.docstatus === 0 && !frm.is_new() && frm.doc.status !== "Rejected") {
			if (frappe.user.has_role("Sales Manager")) {
				frm.add_custom_button(__("Approve"), () => frm.trigger("approve"));
				frm.add_custom_button(__("Reject"), () => frm.trigger("reject"));
			}
		}

		if (frm.doc.docstatus === 1 && ["Approved", "Partly Returned"].includes(frm.doc.status)) {
			frm.add_custom_button(
				__("Return"),
				() => {
					frappe.model.open_mapped_doc({
						method: "erpnext.selling.doctype.return_authorization.mapper.make_return_delivery_note",
						frm: frm,
					});
				},
				__("Create")
			);
			frm.page.set_inner_btn_group_as_primary(__("Create"));
		}
	},

	set_status_indicator(frm) {
		if (frm.doc.status === "Rejected") {
			frm.page.set_indicator(__("Rejected"), "red");
		}
	},

	delivery_note(frm) {
		frm.clear_table("items");
		frm.refresh_field("items");
		if (!frm.doc.delivery_note) {
			return;
		}
		frm.trigger("get_items");
	},

	get_items(frm) {
		frappe.call({
			method: "erpnext.selling.doctype.return_authorization.return_authorization.get_returnable_items",
			args: { delivery_note: frm.doc.delivery_note },
			freeze: true,
			callback(r) {
				(r.message || []).forEach((row) => {
					frm.add_child("items", {
						dn_detail: row.dn_detail,
						item_code: row.item_code,
						item_name: row.item_name,
						uom: row.uom,
						stock_uom: row.stock_uom,
						conversion_factor: row.conversion_factor,
						delivered_qty: row.delivered_qty,
						requested_qty: row.returnable_qty,
					});
				});
				frm.refresh_field("items");
			},
		});
	},

	approve(frm) {
		frappe.confirm(__("Approve this return authorization with the approved quantities entered?"), () => {
			frm.save().then(() => frm.call("approve").then(() => frm.reload_doc()));
		});
	},

	reject(frm) {
		frappe.confirm(__("Reject this return authorization?"), () => {
			frm.call("reject").then(() => frm.reload_doc());
		});
	},
});
