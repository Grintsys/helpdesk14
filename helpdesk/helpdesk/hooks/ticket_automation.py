import frappe
from frappe.utils import escape_html

from helpdesk.api.public_portal import STATUS_LABELS_ES, get_ticket_tracking_token

SUPPORT_SENDER_EMAIL = "soporte@grintsys.com"


def get_ticket_tracking_url(ticket_doc) -> str:
	token = get_ticket_tracking_token(ticket_doc)
	base_url = (frappe.utils.get_url() or "https://leaf.grintsys.com").rstrip("/")
	if base_url.startswith("http://leaf.grintsys.com"):
		base_url = base_url.replace("http://", "https://", 1)
	return f"{base_url}/soporte?ticket={ticket_doc.name}&token={token}"


_get_tracking_url = get_ticket_tracking_url


def _can_notify_recipient(email: str) -> bool:
	if not email:
		return False
	clean = email.strip().lower()
	if not clean or clean == SUPPORT_SENDER_EMAIL:
		return False
	return bool(frappe.db.exists("Email Account", {"enable_outgoing": 1}))


def _render_email_card(title: str, badge: str, body_html: str, tracking_url: str, ticket_id: str) -> str:
	return (
		'<div style="font-family:-apple-system,BlinkMacSystemFont,Segoe UI,Roboto,Arial,sans-serif;'
		'max-width:580px;margin:0 auto;border:1px solid #e2e8f0;border-radius:14px;overflow:hidden;color:#0f172a;">'
		'<div style="background:#083244;color:#ffffff;padding:20px 24px;">'
		'<div style="font-size:12px;letter-spacing:0.08em;text-transform:uppercase;opacity:0.85;">GRINTSYS · Centro de Soporte</div>'
		f'<div style="font-size:20px;font-weight:700;margin-top:4px;">{escape_html(title)}</div>'
		"</div>"
		'<div style="padding:24px;background:#ffffff;font-size:14px;line-height:1.6;">'
		f'<div style="display:inline-block;padding:4px 12px;border-radius:999px;background:#e0f2fe;color:#0369a1;'
		f'font-size:12px;font-weight:700;margin-bottom:14px;">{escape_html(badge)}</div>'
		f"{body_html}"
		'<div style="margin:22px 0 14px;">'
		f'<a href="{tracking_url}" style="display:inline-block;padding:11px 20px;border-radius:8px;'
		'background:#083244;color:#ffffff;text-decoration:none;font-weight:700;font-size:14px;">'
		f"Ver estado del Ticket #{escape_html(str(ticket_id))}</a>"
		"</div>"
		'<div style="margin-top:16px;padding:10px 14px;background:#fef3c7;border:1px solid #fde68a;'
		'border-radius:8px;font-size:12.5px;color:#92400e;">'
		"<strong>Aviso:</strong> Este correo es solo informativo, por favor no responda a este correo. "
		"Para dar seguimiento o agregar respuestas, utilice únicamente el portal de soporte."
		"</div>"
		"</div>"
		'<div style="padding:14px 24px;background:#f8fafc;border-top:1px solid #e2e8f0;font-size:12px;color:#64748b;">'
		"<strong>GRINTSYS</strong> · Soporte LEAF ERP · soporte@grintsys.com"
		"</div>"
		"</div>"
	)


def _send_auto_email(recipient: str, subject: str, html_body: str, ticket_name: str):
	if not _can_notify_recipient(recipient):
		return
	try:
		frappe.sendmail(
			recipients=[recipient],
			sender=SUPPORT_SENDER_EMAIL,
			subject=subject,
			message=html_body,
			reference_doctype="HD Ticket",
			reference_name=str(ticket_name),
			delayed=False,
		)
	except Exception:
		frappe.log_error(title="Helpdesk Auto Email Error", message=frappe.get_traceback())


def on_ticket_after_insert(doc, method=None):
	"""Enqueue AI pre-classification and send automatic acknowledgement email when a new HD Ticket is created."""
	if frappe.flags.in_test or frappe.flags.in_install or frappe.flags.in_migrate:
		return

	# Always enqueue background AI pre-classification (Customer fuzzy match + service/weight suggestion)
	try:
		frappe.enqueue(
			"helpdesk.helpdesk.hooks.ai_classifier.classify_ticket_job",
			ticket_name=str(doc.name),
			queue="short",
			enqueue_after_commit=True,
		)
	except Exception:
		frappe.log_error(title="HelpDesk AI Enqueue Warning", message=frappe.get_traceback())

	if doc.flags.get("skip_auto_reply"):
		return
	if frappe.db.exists("Notification", {"document_type": "HD Ticket", "event": "New", "enabled": 1}):
		return
	recipient = (doc.raised_by or "").strip().lower()
	if not _can_notify_recipient(recipient):
		return

	tracking_url = _get_tracking_url(doc)
	body = (
		f"<p>Hemos recibido tu solicitud de soporte con el número <strong>#{escape_html(str(doc.name))}</strong>.</p>"
		f"<p><strong>Asunto:</strong> {escape_html(doc.subject or '')}<br>"
		"<strong>Estado actual:</strong> Abierto</p>"
		'<p style="padding:12px 14px;background:#f0fdfa;border:1px solid #99f6e4;border-radius:8px;color:#0f766e;">'
		"<strong>Ya estamos en proceso de asignación de un agente de soporte</strong> para atender tu caso lo antes posible."
		"</p>"
	)
	html = _render_email_card(
		title=f"Ticket #{doc.name} recibido",
		badge="Estado: Abierto · Asignando agente",
		body_html=body,
		tracking_url=tracking_url,
		ticket_id=str(doc.name),
	)
	_send_auto_email(
		recipient=recipient,
		subject=f"[GRINTSYS Soporte] Ticket #{doc.name} recibido: {doc.subject}",
		html_body=html,
		ticket_name=str(doc.name),
	)


def on_ticket_on_update(doc, method=None):
	"""Notify client automatically when ticket status changes to Resolved or Closed."""
	if frappe.flags.in_test or frappe.flags.in_install or frappe.flags.in_migrate:
		return
	if frappe.db.exists("Notification", {"document_type": "HD Ticket", "event": "Value Change", "enabled": 1}):
		return
	prev = doc.get_doc_before_save()
	if not prev or prev.status == doc.status:
		return
	if doc.status not in ("Resolved", "Closed"):
		return

	recipient = (doc.raised_by or "").strip().lower()
	if not _can_notify_recipient(recipient):
		return

	status_es = STATUS_LABELS_ES.get(doc.status, doc.status)
	tracking_url = _get_tracking_url(doc)
	body = (
		f"<p>Te informamos que tu ticket <strong>#{escape_html(str(doc.name))}</strong> "
		f"({escape_html(doc.subject or '')}) ha cambiado al estado <strong>{escape_html(status_es)}</strong>.</p>"
		"<p>Si el inconveniente persiste o necesitas apoyo adicional, ingresa al enlace del portal de soporte "
		"y envía una respuesta para reabrir tu ticket automáticamente.</p>"
	)
	html = _render_email_card(
		title=f"Actualización de Ticket #{doc.name}",
		badge=f"Estado: {status_es}",
		body_html=body,
		tracking_url=tracking_url,
		ticket_id=str(doc.name),
	)
	_send_auto_email(
		recipient=recipient,
		subject=f"[GRINTSYS Soporte] Ticket #{doc.name} {status_es}: {doc.subject}",
		html_body=html,
		ticket_name=str(doc.name),
	)


def on_communication_after_insert(doc, method=None):
	"""Auto-reopen ticket when client replies (email or portal) and mark Replied when agent responds."""
	if frappe.flags.in_test or frappe.flags.in_install or frappe.flags.in_migrate:
		return
	if doc.reference_doctype != "HD Ticket" or not doc.reference_name:
		return
	if doc.communication_type != "Communication":
		return
	if not frappe.db.exists("HD Ticket", doc.reference_name):
		return

	sender = (doc.sender or "").strip().lower()
	ticket = frappe.get_doc("HD Ticket", doc.reference_name)

	# Client reply (via incoming email or /soporte portal)
	if doc.sent_or_received == "Received":
		if sender == SUPPORT_SENDER_EMAIL:
			return

		was_reopened = ticket.status in ("Replied", "Resolved", "Closed")
		if was_reopened:
			frappe.db.set_value("HD Ticket", ticket.name, "status", "Open")
			ticket.status = "Open"

			recipient = (ticket.raised_by or sender).strip().lower()
			if _can_notify_recipient(recipient):
				tracking_url = _get_tracking_url(ticket)
				body = (
					f"<p>Hemos recibido tu nueva respuesta en el ticket <strong>#{escape_html(str(ticket.name))}</strong>.</p>"
					'<p style="padding:12px 14px;background:#eff6ff;border:1px solid #bfdbfe;border-radius:8px;color:#1d4ed8;">'
					"Tu ticket ha sido <strong>reabierto automáticamente</strong> y nuestro equipo de soporte ya fue notificado para continuar atendiéndote."
					"</p>"
				)
				html = _render_email_card(
					title=f"Ticket #{ticket.name} reabierto",
					badge="Estado: Abierto · En revisión",
					body_html=body,
					tracking_url=tracking_url,
					ticket_id=str(ticket.name),
				)
				_send_auto_email(
					recipient=recipient,
					subject=f"[GRINTSYS Soporte] Ticket #{ticket.name} reabierto: {ticket.subject}",
					html_body=html,
					ticket_name=str(ticket.name),
				)

	# Agent reply from Desk/Helpdesk -> mark Open ticket as Replied
	elif doc.sent_or_received == "Sent":
		if ticket.status == "Open":
			frappe.db.set_value("HD Ticket", ticket.name, "status", "Replied")
