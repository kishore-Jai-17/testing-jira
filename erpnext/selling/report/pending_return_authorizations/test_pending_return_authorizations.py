# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
# See license.txt

import frappe
from frappe.utils import add_days, today

from erpnext.selling.doctype.return_authorization import test_return_authorization
from erpnext.selling.report.pending_return_authorizations.pending_return_authorizations import execute
from erpnext.tests.utils import ERPNextTestSuite


class TestPendingReturnAuthorizations(ERPNextTestSuite):
	def setUp(self):
		super().setUp()
		# the module, not the class, so the helper's own tests are not collected a second time here
		self.helper = test_return_authorization.TestReturnAuthorization()

	def names(self, **filters):
		_columns, data = execute(filters)
		return {row.return_authorization for row in data}

	def test_lists_only_pending_rows(self):
		helper = self.helper
		dn = helper.make_delivery_note(10)

		draft = helper.make_authorization(dn, [1])
		approved = helper.make_authorization(dn, [2], submit=True)
		partly = helper.make_authorization(dn, [3], submit=True)
		helper.make_return(partly, qty=1).submit()
		done = helper.make_authorization(dn, [3], submit=True)
		helper.make_return(done, qty=3).submit()
		cancelled = helper.make_authorization(dn, [1], submit=True)
		cancelled.cancel()

		names = self.names(delivery_note=dn.name)
		self.assertEqual(names, {approved.name, partly.name})
		self.assertNotIn(draft.name, names)
		self.assertNotIn(done.name, names)
		self.assertNotIn(cancelled.name, names)

		_columns, data = execute({"delivery_note": dn.name})
		pending = {row.return_authorization: row.pending_qty for row in data}
		self.assertEqual(pending[approved.name], 2)
		self.assertEqual(pending[partly.name], 2)

	def test_filters(self):
		helper = self.helper
		dn = helper.make_delivery_note(10)
		doc = helper.make_authorization(dn, [2], submit=True)

		self.assertIn(doc.name, self.names(company=dn.company, customer=dn.customer))
		self.assertNotIn(doc.name, self.names(customer="_Test Customer 1"))
		self.assertIn(doc.name, self.names(from_date=today(), to_date=today()))
		self.assertNotIn(doc.name, self.names(from_date=add_days(today(), 1)))
		self.assertNotIn(doc.name, self.names(to_date=add_days(today(), -1)))

	def test_user_permissions_apply(self):
		helper = self.helper
		dn = helper.make_delivery_note(10)
		doc = helper.make_authorization(dn, [2], submit=True)
		user = helper.make_user("rma-report-user@example.com", ["Sales User"])

		with self.set_user(user):
			self.assertIn(doc.name, self.names(delivery_note=dn.name))

		frappe.get_doc(
			{
				"doctype": "User Permission",
				"user": user,
				"allow": "Customer",
				"for_value": "_Test Customer 1",
			}
		).insert(ignore_permissions=True)
		frappe.clear_cache(user=user)

		with self.set_user(user):
			self.assertNotIn(doc.name, self.names(delivery_note=dn.name))

	def test_empty_result(self):
		columns, data = execute({"delivery_note": "DN-DOES-NOT-EXIST"})
		self.assertEqual(data, [])
		self.assertTrue(columns)

	def test_report_is_registered(self):
		self.assertEqual(
			frappe.db.get_value("Report", "Pending Return Authorizations", "ref_doctype"),
			"Return Authorization",
		)
