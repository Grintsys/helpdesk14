import frappe

no_cache = 1


def get_context(context):
	context.no_cache = 1
	context.title = "Soporte Técnico | GRINTSYS · LEAF ERP"
	context.ticket_types = [
		t.name
		for t in frappe.get_all(
			"HD Ticket Type",
			fields=["name"],
			order_by="name asc",
			ignore_permissions=True,
		)
	]
	context.csrf_token = frappe.sessions.get_csrf_token()
	context.turnstile_site_key = frappe.local.conf.get("turnstile_site_key") or ""
	context.is_system_user = (
		frappe.session.user != "Guest"
		and frappe.db.get_value("User", frappe.session.user, "user_type") == "System User"
	)
