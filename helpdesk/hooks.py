app_name = "helpdesk"
app_title = "Helpdesk"
app_publisher = "Frappe Technologies"
app_description = "Customer Service Software"
app_icon = "octicon octicon-file-directory"
app_color = "grey"
app_email = "hello@frappe.io"
app_license = "AGPLv3"

before_install = "helpdesk.setup.install.before_install"
after_install = "helpdesk.setup.install.after_install"

website_route_rules = [
	{
		"from_route": "/helpdesk/<path:app_path>",
		"to_route": "helpdesk",
	},
]

jinja = {
	"methods": [
		"helpdesk.helpdesk.hooks.ticket_automation.get_ticket_tracking_url",
	]
}

doc_events = {
	"Contact": {
		"before_insert": "helpdesk.helpdesk.hooks.contact.before_insert",
	},
	"Assignment Rule": {
		"on_trash": "helpdesk.overrides.on_assignment_rule_trash",
	},
	"HD Ticket": {
		"after_insert": "helpdesk.helpdesk.hooks.ticket_automation.on_ticket_after_insert",
		"on_update": "helpdesk.helpdesk.hooks.ticket_automation.on_ticket_on_update",
	},
	"Communication": {
		"after_insert": "helpdesk.helpdesk.hooks.ticket_automation.on_communication_after_insert",
	},
}

has_permission = {
	"HD Ticket": "helpdesk.helpdesk.doctype.hd_ticket.hd_ticket.has_permission",
}
