import base64
import hashlib
import hmac
import os
import re

import frappe
from frappe import _
from frappe.utils import escape_html, validate_email_address

ALLOWED_IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".gif"}
MAX_ATTACHMENT_BYTES = 5 * 1024 * 1024  # 5 MB

STATUS_LABELS_ES = {
	"Open": "Abierto",
	"Replied": "Respondido",
	"Resolved": "Resuelto",
	"Closed": "Cerrado",
}


def _clean_tag(value: str) -> str:
	cleaned = re.sub(r"[,;#<>\"']+", " ", (value or "").strip())
	cleaned = re.sub(r"\s+", " ", cleaned).strip()
	return cleaned[:60]


def get_ticket_tracking_token(doc) -> str:
	secret = frappe.local.conf.get("encryption_key") or "grintsys_helpdesk_portal_key"
	raised_by = (doc.get("raised_by") or "").strip().lower()
	raw = f"HDTicket:{doc.get('name')}:{raised_by}:{doc.get('creation')}:{secret}".encode("utf-8")
	return hashlib.sha256(raw).hexdigest()[:20]


def _verify_ticket_access(doc, email: str = None, token: str = None) -> bool:
	if token and hmac.compare_digest(str(token).strip(), get_ticket_tracking_token(doc)):
		return True
	if email and (doc.raised_by or "").strip().lower() == email.strip().lower():
		return True
	return False


def _save_screenshot(ticket_name: str, screenshot_name: str, screenshot_data: str):
	if not screenshot_data:
		return None

	raw_b64 = screenshot_data.strip()
	if "," in raw_b64 and raw_b64.lower().startswith("data:"):
		raw_b64 = raw_b64.split(",", 1)[1]

	try:
		file_bytes = base64.b64decode(raw_b64)
	except Exception:
		frappe.throw(_("La captura de pantalla no tiene un formato válido."))

	if len(file_bytes) > MAX_ATTACHMENT_BYTES:
		frappe.throw(_("La captura de pantalla supera el límite permitido de 5 MB."))

	safe_name = os.path.basename((screenshot_name or "captura.png").strip()) or "captura.png"
	_, ext = os.path.splitext(safe_name)
	if ext.lower() not in ALLOWED_IMAGE_EXTENSIONS:
		frappe.throw(_("Solo se permiten imágenes PNG, JPG, JPEG, WEBP o GIF."))

	file_doc = frappe.get_doc(
		{
			"doctype": "File",
			"file_name": safe_name,
			"attached_to_doctype": "HD Ticket",
			"attached_to_name": str(ticket_name),
			"content": file_bytes,
			"is_private": 1,
		}
	)
	file_doc.insert(ignore_permissions=True)
	return file_doc.file_url


def _get_public_messages(ticket_name: str):
	comms = frappe.get_all(
		"Communication",
		filters={
			"reference_doctype": "HD Ticket",
			"reference_name": str(ticket_name),
			"communication_type": "Communication",
		},
		fields=["name", "sender", "sender_full_name", "sent_or_received", "content", "creation"],
		order_by="creation asc",
	)
	result = []
	for c in comms:
		result.append(
			{
				"id": c.name,
				"sender": c.sender_full_name or c.sender or ("Cliente" if c.sent_or_received == "Received" else "Soporte GRINTSYS"),
				"is_client": c.sent_or_received == "Received",
				"content": c.content or "",
				"creation": str(c.creation),
			}
		)
	return result


@frappe.whitelist(allow_guest=True)
def get_portal_options():
	"""Return active HD Ticket Types for the public support portal."""
	ticket_types = frappe.get_all(
		"HD Ticket Type",
		fields=["name"],
		order_by="name asc",
		ignore_permissions=True,
	)
	return {
		"ticket_types": [t.name for t in ticket_types],
	}


@frappe.whitelist(allow_guest=True)
def submit_public_ticket(
	full_name: str,
	email: str,
	phone: str,
	company_name: str,
	description: str,
	ticket_type: str = None,
	subject: str = None,
	screenshot_name: str = None,
	screenshot_data: str = None,
):
	"""Create an HD Ticket from the public support portal without granting ERP login access."""
	full_name = (full_name or "").strip()
	email = (email or "").strip().lower()
	phone = (phone or "").strip()
	company_name = (company_name or "").strip()
	description = (description or "").strip()
	ticket_type = (ticket_type or "").strip()
	subject = (subject or "").strip()

	if not full_name:
		frappe.throw(_("Por favor ingresa tu nombre."))
	if not email or not validate_email_address(email):
		frappe.throw(_("Por favor ingresa un correo electrónico válido."))
	if not phone:
		frappe.throw(_("Por favor ingresa tu número de teléfono."))
	if not company_name:
		frappe.throw(_("Por favor ingresa el nombre de tu empresa."))
	if not description:
		frappe.throw(_("Por favor describe el problema o solicitud."))

	if not subject:
		prefix = f"[{company_name}] "
		short_desc = description.splitlines()[0][:75]
		subject = f"{prefix}{short_desc}"
	elif company_name.lower() not in subject.lower():
		subject = f"[{company_name}] {subject}"
	subject = subject[:140]

	safe_desc = escape_html(description).replace("\n", "<br>")
	formatted_description = (
		'<div style="margin-bottom:12px;padding:12px 14px;background:#f8fafc;'
		'border:1px solid #e2e8f0;border-radius:8px;font-size:13px;line-height:1.6;">'
		f"<strong>Empresa:</strong> {escape_html(company_name)}<br>"
		f"<strong>Solicitante:</strong> {escape_html(full_name)}<br>"
		f"<strong>Teléfono:</strong> {escape_html(phone)}<br>"
		f"<strong>Correo:</strong> {escape_html(email)}"
		"</div>"
		f"<div>{safe_desc}</div>"
	)

	ticket_data = {
		"doctype": "HD Ticket",
		"subject": subject,
		"description": formatted_description,
		"raised_by": email,
		"status": "Open",
		"via_customer_portal": 1,
	}

	if ticket_type and frappe.db.exists("HD Ticket Type", ticket_type):
		ticket_data["ticket_type"] = ticket_type

	doc = frappe.get_doc(ticket_data)
	doc.flags.ignore_permissions = True
	doc.insert(ignore_permissions=True)

	company_tag = _clean_tag(company_name)
	if company_tag:
		try:
			doc.add_tag(company_tag)
		except Exception:
			frappe.log_error(title="Public Portal Add Tag Warning", message=frappe.get_traceback())

	if screenshot_data:
		file_url = _save_screenshot(doc.name, screenshot_name, screenshot_data)
		if file_url:
			frappe.db.set_value("HD Ticket", doc.name, "attachment", file_url, update_modified=False)

	frappe.db.commit()

	tracking_token = get_ticket_tracking_token(doc)
	base_url = (frappe.utils.get_url() or "").rstrip("/")
	tracking_url = f"{base_url}/soporte?ticket={doc.name}&token={tracking_token}"

	# Best-effort confirmation email (never blocks ticket creation if SMTP is not configured yet)
	try:
		if frappe.db.exists("Email Account", {"enable_outgoing": 1}):
			frappe.sendmail(
				recipients=[email],
				subject=f"[GRINTSYS Soporte] Ticket #{doc.name} recibido: {subject}",
				message=(
					f"<p>Hola {escape_html(full_name)},</p>"
					f"<p>Hemos recibido tu solicitud de soporte con el número <strong>#{doc.name}</strong>.</p>"
					f"<p><strong>Empresa:</strong> {escape_html(company_name)}<br>"
					f"<strong>Estado actual:</strong> Abierto</p>"
					f'<p>Puedes consultar el estado y responder mensajes en cualquier momento desde:<br>'
					f'<a href="{tracking_url}">{tracking_url}</a></p>'
					"<p>Atentamente,<br><strong>Equipo de Soporte GRINTSYS</strong></p>"
				),
				reference_doctype="HD Ticket",
				reference_name=str(doc.name),
			)
	except Exception:
		frappe.log_error(title="Public Portal Email Confirmation Warning", message=frappe.get_traceback())

	return {
		"ticket_id": str(doc.name),
		"subject": doc.subject,
		"status": doc.status,
		"status_label": STATUS_LABELS_ES.get(doc.status, doc.status),
		"tracking_token": tracking_token,
		"tracking_url": tracking_url,
	}


@frappe.whitelist(allow_guest=True)
def lookup_public_tickets(email: str = None, ticket_id: str = None, token: str = None):
	"""Look up a single ticket (by ticket_id + email/token) or list tickets by email."""
	email = (email or "").strip().lower()
	ticket_id = (str(ticket_id).strip().lstrip("#") if ticket_id is not None else "")
	token = (token or "").strip()

	if ticket_id:
		if not frappe.db.exists("HD Ticket", ticket_id):
			frappe.throw(_("No se encontró un ticket con ese número."))

		doc = frappe.get_doc("HD Ticket", ticket_id)
		if not _verify_ticket_access(doc, email=email, token=token):
			frappe.throw(_("El correo o enlace no coincide con el titular de este ticket."))

		return {
			"mode": "detail",
			"ticket": {
				"ticket_id": str(doc.name),
				"subject": doc.subject,
				"status": doc.status,
				"status_label": STATUS_LABELS_ES.get(doc.status, doc.status),
				"priority": doc.priority or "",
				"ticket_type": doc.ticket_type or "",
				"creation": str(doc.creation),
				"modified": str(doc.modified),
				"description": doc.description or "",
				"has_attachment": bool(doc.attachment),
				"tracking_token": get_ticket_tracking_token(doc),
				"messages": _get_public_messages(doc.name),
			},
		}

	if not email or not validate_email_address(email):
		frappe.throw(_("Ingresa tu correo electrónico para consultar tus tickets."))

	rows = frappe.db.sql(
		"""
		SELECT name, subject, status, ticket_type, creation, modified, raised_by
		FROM `tabHD Ticket`
		WHERE LOWER(IFNULL(raised_by, '')) = %s
		ORDER BY creation DESC
		LIMIT 30
		""",
		(email,),
		as_dict=True,
	)

	tickets = []
	for r in rows:
		tickets.append(
			{
				"ticket_id": str(r.name),
				"subject": r.subject,
				"status": r.status,
				"status_label": STATUS_LABELS_ES.get(r.status, r.status),
				"ticket_type": r.ticket_type or "",
				"creation": str(r.creation),
				"modified": str(r.modified),
				"tracking_token": get_ticket_tracking_token(r),
			}
		)

	return {
		"mode": "list",
		"tickets": tickets,
	}


@frappe.whitelist(allow_guest=True)
def reply_public_ticket(
	ticket_id: str,
	message: str = "",
	email: str = None,
	token: str = None,
	screenshot_name: str = None,
	screenshot_data: str = None,
):
	"""Append a client reply to an existing HD Ticket from the public portal."""
	ticket_id = str(ticket_id or "").strip().lstrip("#")
	message = (message or "").strip()

	if not ticket_id or not frappe.db.exists("HD Ticket", ticket_id):
		frappe.throw(_("Ticket no encontrado."))

	if not message and not screenshot_data:
		frappe.throw(_("Escribe un mensaje o adjunta una captura antes de enviar."))

	doc = frappe.get_doc("HD Ticket", ticket_id)
	if not _verify_ticket_access(doc, email=email, token=token):
		frappe.throw(_("No tienes permiso para responder a este ticket."))

	if doc.status == "Closed":
		frappe.throw(_("Este ticket ya se encuentra cerrado. Por favor crea un nuevo ticket si necesitas más ayuda."))

	safe_msg = escape_html(message).replace("\n", "<br>") if message else "<em>(Captura de pantalla adjunta)</em>"
	if screenshot_data:
		file_url = _save_screenshot(doc.name, screenshot_name, screenshot_data)
		if file_url:
			safe_msg += f'<br><span style="font-size:12px;color:#475569;">📎 Archivo adjunto: {escape_html(os.path.basename(screenshot_name or "captura.png"))}</span>'

	comm = frappe.get_doc(
		{
			"doctype": "Communication",
			"communication_type": "Communication",
			"communication_medium": "Email",
			"sent_or_received": "Received",
			"reference_doctype": "HD Ticket",
			"reference_name": str(doc.name),
			"sender": doc.raised_by,
			"subject": f"Re: {doc.subject}",
			"content": safe_msg,
			"status": "Linked",
		}
	)
	comm.insert(ignore_permissions=True)

	if doc.status in ("Replied", "Resolved"):
		frappe.db.set_value("HD Ticket", doc.name, "status", "Open")
		doc.status = "Open"

	frappe.db.commit()

	return {
		"ticket_id": str(doc.name),
		"status": doc.status,
		"status_label": STATUS_LABELS_ES.get(doc.status, doc.status),
		"messages": _get_public_messages(doc.name),
	}
