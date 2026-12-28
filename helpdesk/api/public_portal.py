import base64
import hashlib
import hmac
import io
import os
import re
import secrets
import time

import frappe
from frappe import _
from frappe.utils import escape_html, sanitize_html, validate_email_address

ALLOWED_IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".gif"}
ALLOWED_PIL_FORMATS = {"PNG": ".png", "JPEG": ".jpg", "WEBP": ".webp", "GIF": ".gif"}
MAX_ATTACHMENT_BYTES = 5 * 1024 * 1024  # 5 MB
MAX_IMAGE_DIMENSION = 4096

MAX_LEN_NAME = 100
MAX_LEN_COMPANY = 120
MAX_LEN_PHONE = 30
MAX_LEN_SUBJECT = 140
MAX_LEN_DESCRIPTION = 10000
MAX_LEN_MESSAGE = 5000
MIN_FORM_SECONDS = 2

OTP_TTL_SECONDS = 600  # 10 minutes
OTP_MAX_ATTEMPTS = 5
SESSION_TTL_SECONDS = 1800  # 30 minutes

NO_REPLY_BANNER_HTML = (
	'<div style="margin-top:16px;padding:10px 14px;background:#fef3c7;border:1px solid #fde68a;'
	'border-radius:8px;font-size:12.5px;color:#92400e;">'
	"<strong>Aviso:</strong> Este correo es solo informativo, por favor no responda a este correo. "
	"Para dar seguimiento o agregar respuestas, utilice únicamente el portal de soporte."
	"</div>"
)

STATUS_LABELS_ES = {
	"Open": "Abierto",
	"Replied": "Respondido",
	"Resolved": "Resuelto",
	"Closed": "Cerrado",
}


def _client_ip() -> str:
	return (
		getattr(frappe.local, "request_ip", None)
		or (frappe.request.remote_addr if getattr(frappe, "request", None) else None)
		or "local"
	)


def _enforce_rate_limit(action: str, limit: int, window_seconds: int, identifier: str = None):
	"""Redis-backed fixed-window rate limiter per IP or identifier."""
	if frappe.flags.in_test:
		return
	ident = identifier or _client_ip()
	cache_key = f"hd_portal_rl:{action}:{ident}"
	cache = frappe.cache()
	current = int(cache.get_value(cache_key) or 0)
	if current >= limit:
		frappe.throw(
			_("Has alcanzado el límite temporal de solicitudes. Por favor espera unos minutos e intenta nuevamente."),
			frappe.TooManyRequestsError,
		)
	if current == 0:
		cache.set_value(cache_key, 1, expires_in_sec=window_seconds)
	else:
		try:
			cache.incrby(cache_key, 1)
		except Exception:
			cache.set_value(cache_key, current + 1, expires_in_sec=window_seconds)


def _check_honeypot(website_url: str = None, form_loaded_at=None):
	if (website_url or "").strip():
		frappe.throw(_("Solicitud rechazada por validación anti-spam."))
	if form_loaded_at is not None and str(form_loaded_at).strip():
		try:
			loaded_ts = float(form_loaded_at)
			if loaded_ts > 1e12:
				loaded_ts = loaded_ts / 1000.0
			elapsed = time.time() - loaded_ts
			if elapsed < MIN_FORM_SECONDS:
				frappe.throw(_("Por favor completa el formulario con calma antes de enviarlo."))
		except ValueError:
			pass


def _verify_turnstile(turnstile_token: str = None):
	"""Verify Cloudflare Turnstile token server-side when turnstile_secret_key is configured."""
	if frappe.flags.in_test:
		return
	secret_key = (frappe.local.conf.get("turnstile_secret_key") or "").strip()
	if not secret_key:
		return
	token = (turnstile_token or "").strip()
	if not token:
		frappe.throw(_("Por favor completa la verificación de seguridad antes de enviar."))

	try:
		import requests

		resp = requests.post(
			"https://challenges.cloudflare.com/turnstile/v0/siteverify",
			data={
				"secret": secret_key,
				"response": token,
				"remoteip": _client_ip(),
			},
			timeout=6,
		)
		result = resp.json()
	except Exception:
		frappe.log_error(title="Cloudflare Turnstile Verify Error", message=frappe.get_traceback())
		frappe.throw(_("No se pudo validar la verificación de seguridad. Intenta nuevamente en unos segundos."))

	if not result.get("success"):
		frappe.throw(_("La verificación de seguridad expiró o no es válida. Por favor intenta nuevamente."))


def _clean_tag(value: str) -> str:
	cleaned = re.sub(r"[,;#<>\"']+", " ", (value or "").strip())
	cleaned = re.sub(r"\s+", " ", cleaned).strip()
	return cleaned[:60]


def get_ticket_tracking_token(doc) -> str:
	secret = frappe.local.conf.get("encryption_key") or "grintsys_helpdesk_portal_key"
	raised_by = (doc.get("raised_by") or "").strip().lower()
	raw = f"HDTicket:{doc.get('name')}:{raised_by}:{doc.get('creation')}:{secret}".encode("utf-8")
	return hashlib.sha256(raw).hexdigest()[:20]


def _verify_ticket_token(doc, token: str = None) -> bool:
	if not token:
		return False
	return hmac.compare_digest(str(token).strip(), get_ticket_tracking_token(doc))


def _build_tracking_url(ticket_doc) -> str:
	token = get_ticket_tracking_token(ticket_doc)
	base_url = (frappe.utils.get_url() or "https://leaf.grintsys.com").rstrip("/")
	if base_url.startswith("http://leaf.grintsys.com"):
		base_url = base_url.replace("http://", "https://", 1)
	return f"{base_url}/soporte?ticket={ticket_doc.name}&token={token}"


def _hash_otp(email: str, code: str) -> str:
	secret = frappe.local.conf.get("encryption_key") or "grintsys_helpdesk_portal_key"
	return hashlib.sha256(f"OTP:{email.lower()}:{code}:{secret}".encode("utf-8")).hexdigest()


def _get_session_email(session_token: str) -> str:
	token = (session_token or "").strip()
	if not token:
		return ""
	data = frappe.cache().get_value(f"hd_portal_sess:{token}")
	if isinstance(data, dict) and data.get("email"):
		return str(data["email"]).strip().lower()
	return ""


def _get_authorized_customers_for_email(email: str) -> list:
	"""Return ERPNext Customers linked to Contacts with hd_ver_tickets_empresas=1 matching email."""
	email = (email or "").strip().lower()
	if not email or not frappe.db.has_column("Contact", "hd_ver_tickets_empresas"):
		return []

	contacts = frappe.db.sql(
		"""
		SELECT DISTINCT c.name
		FROM `tabContact` c
		LEFT JOIN `tabContact Email` ce ON ce.parent = c.name
		WHERE IFNULL(c.hd_ver_tickets_empresas, 0) = 1
		  AND (
			LOWER(IFNULL(c.email_id, '')) = %s
			OR LOWER(IFNULL(ce.email_id, '')) = %s
		  )
		""",
		(email, email),
		as_dict=True,
	)
	if not contacts:
		return []

	contact_names = [c.name for c in contacts]
	links = frappe.get_all(
		"Dynamic Link",
		filters={
			"parenttype": "Contact",
			"parent": ["in", contact_names],
			"link_doctype": "Customer",
		},
		pluck="link_name",
		ignore_permissions=True,
	)
	return sorted({str(c).strip() for c in links if c})


def _can_access_ticket(doc, token: str = None, session_token: str = None) -> bool:
	if _verify_ticket_token(doc, token=token):
		return True
	sess_email = _get_session_email(session_token)
	if not sess_email:
		return False
	if (doc.raised_by or "").strip().lower() == sess_email:
		return True
	authorized_customers = _get_authorized_customers_for_email(sess_email)
	if authorized_customers and (doc.get("cliente_erp") or "") in authorized_customers:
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
	base_stem, ext = os.path.splitext(safe_name)
	if ext.lower() not in ALLOWED_IMAGE_EXTENSIONS:
		frappe.throw(_("Solo se permiten imágenes PNG, JPG, JPEG, WEBP o GIF."))

	try:
		from PIL import Image

		img_check = Image.open(io.BytesIO(file_bytes))
		detected_fmt = (img_check.format or "").upper()
		if detected_fmt not in ALLOWED_PIL_FORMATS:
			frappe.throw(_("El archivo adjunto no es una imagen válida (PNG, JPG, WEBP o GIF)."))
		img_check.verify()

		img = Image.open(io.BytesIO(file_bytes))
		if img.width > MAX_IMAGE_DIMENSION or img.height > MAX_IMAGE_DIMENSION:
			img.thumbnail((MAX_IMAGE_DIMENSION, MAX_IMAGE_DIMENSION))

		clean_buf = io.BytesIO()
		if detected_fmt == "JPEG":
			if img.mode in ("RGBA", "P"):
				img = img.convert("RGB")
			img.save(clean_buf, format="JPEG", quality=88, optimize=True)
		elif detected_fmt == "WEBP":
			img.save(clean_buf, format="WEBP", quality=88)
		elif detected_fmt == "GIF":
			img.save(clean_buf, format="GIF")
		else:
			img.save(clean_buf, format="PNG", optimize=True)
		clean_bytes = clean_buf.getvalue()
		clean_ext = ALLOWED_PIL_FORMATS[detected_fmt]
		clean_stem = re.sub(r"[^A-Za-z0-9._-]+", "_", base_stem).strip("_")[:60] or "captura"
		safe_name = f"{clean_stem}{clean_ext}"
	except frappe.ValidationError:
		raise
	except Exception:
		frappe.throw(_("El archivo adjunto está dañado o no es una imagen válida."))

	file_doc = frappe.get_doc(
		{
			"doctype": "File",
			"file_name": safe_name,
			"attached_to_doctype": "HD Ticket",
			"attached_to_name": str(ticket_name),
			"content": clean_bytes,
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
		safe_content = sanitize_html(c.content or "", always_sanitize=True)
		result.append(
			{
				"id": c.name,
				"sender": c.sender_full_name or c.sender or ("Cliente" if c.sent_or_received == "Received" else "Soporte GRINTSYS"),
				"is_client": c.sent_or_received == "Received",
				"content": safe_content,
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
	return {"ticket_types": [t.name for t in ticket_types]}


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
	website_url: str = None,
	form_loaded_at=None,
	turnstile_token: str = None,
):
	"""Create an HD Ticket from the public support portal with rate limiting, honeypot, Turnstile, and strict validation."""
	_check_honeypot(website_url=website_url, form_loaded_at=form_loaded_at)
	_enforce_rate_limit("submit_ticket", limit=5, window_seconds=3600)
	_verify_turnstile(turnstile_token=turnstile_token)

	full_name = (full_name or "").strip()
	email = (email or "").strip().lower()
	phone = (phone or "").strip()
	company_name = (company_name or "").strip()
	description = (description or "").strip()
	ticket_type = (ticket_type or "").strip()
	subject = (subject or "").strip()

	if not full_name:
		frappe.throw(_("Por favor ingresa tu nombre."))
	if len(full_name) > MAX_LEN_NAME:
		frappe.throw(_("El nombre no puede superar {0} caracteres.").format(MAX_LEN_NAME))
	if not email or not validate_email_address(email):
		frappe.throw(_("Por favor ingresa un correo electrónico válido."))
	if not phone:
		frappe.throw(_("Por favor ingresa tu número de teléfono."))
	if len(phone) > MAX_LEN_PHONE:
		frappe.throw(_("El teléfono no puede superar {0} caracteres.").format(MAX_LEN_PHONE))
	if not company_name:
		frappe.throw(_("Por favor ingresa el nombre de tu empresa."))
	if len(company_name) > MAX_LEN_COMPANY:
		frappe.throw(_("El nombre de la empresa no puede superar {0} caracteres.").format(MAX_LEN_COMPANY))
	if not description:
		frappe.throw(_("Por favor describe el problema o solicitud."))
	if len(description) > MAX_LEN_DESCRIPTION:
		frappe.throw(_("La descripción no puede superar {0} caracteres.").format(MAX_LEN_DESCRIPTION))

	_enforce_rate_limit("submit_ticket_email", limit=5, window_seconds=1800, identifier=email)

	if not subject:
		prefix = f"[{company_name}] "
		short_desc = description.splitlines()[0][:75]
		subject = f"{prefix}{short_desc}"
	elif company_name.lower() not in subject.lower():
		subject = f"[{company_name}] {subject}"
	subject = subject[:MAX_LEN_SUBJECT]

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
	tracking_url = _build_tracking_url(doc)

	return {
		"ticket_id": str(doc.name),
		"subject": doc.subject,
		"status": doc.status,
		"status_label": STATUS_LABELS_ES.get(doc.status, doc.status),
		"tracking_token": tracking_token,
		"tracking_url": tracking_url,
	}


@frappe.whitelist(allow_guest=True)
def request_portal_otp(email: str = None, website_url: str = None, turnstile_token: str = None):
	"""Send a 6-digit No-Reply OTP code to the user's email to unlock their scoped ticket inbox."""
	_check_honeypot(website_url=website_url)
	_enforce_rate_limit("request_otp", limit=5, window_seconds=900)
	_verify_turnstile(turnstile_token=turnstile_token)

	email = (email or "").strip().lower()
	if not email or not validate_email_address(email):
		frappe.throw(_("Por favor ingresa un correo electrónico válido."))

	_enforce_rate_limit("request_otp_email", limit=3, window_seconds=900, identifier=email)

	has_own = bool(
		frappe.db.sql(
			"SELECT 1 FROM `tabHD Ticket` WHERE LOWER(IFNULL(raised_by, '')) = %s LIMIT 1",
			(email,),
		)
	)
	authorized_customers = _get_authorized_customers_for_email(email)

	if (has_own or authorized_customers) and frappe.db.exists("Email Account", {"enable_outgoing": 1}):
		otp_code = f"{secrets.randbelow(1000000):06d}"
		frappe.cache().set_value(
			f"hd_portal_otp:{email}",
			{"hash": _hash_otp(email, otp_code), "attempts": 0},
			expires_in_sec=OTP_TTL_SECONDS,
		)

		message_html = (
			'<div style="font-family:-apple-system,BlinkMacSystemFont,Segoe UI,Roboto,Arial,sans-serif;'
			'max-width:540px;margin:0 auto;border:1px solid #e2e8f0;border-radius:14px;overflow:hidden;color:#0f172a;">'
			'<div style="background:#083244;color:#ffffff;padding:20px 24px;">'
			'<div style="font-size:12px;letter-spacing:0.08em;text-transform:uppercase;opacity:0.85;">GRINTSYS · Centro de Soporte</div>'
			'<div style="font-size:20px;font-weight:700;margin-top:4px;">Código de verificación</div>'
			"</div>"
			'<div style="padding:24px;background:#ffffff;font-size:14px;line-height:1.6;text-align:center;">'
			"<p>Ingresa el siguiente código de 6 dígitos en el portal de soporte para consultar tus tickets:</p>"
			f'<div style="margin:20px auto;display:inline-block;padding:14px 28px;border-radius:12px;'
			'background:#f1f5f9;border:2px dashed #083244;font-size:30px;font-weight:800;letter-spacing:8px;color:#083244;">'
			f"{otp_code}</div>"
			'<p style="font-size:13px;color:#64748b;">Este código expira en <strong>10 minutos</strong> y es de un solo uso.</p>'
			f"{NO_REPLY_BANNER_HTML}"
			"</div>"
			'<div style="padding:14px 24px;background:#f8fafc;border-top:1px solid #e2e8f0;font-size:12px;color:#64748b;text-align:center;">'
			"<strong>GRINTSYS</strong> · Soporte LEAF ERP · soporte@grintsys.com"
			"</div>"
			"</div>"
		)

		try:
			frappe.sendmail(
				recipients=[email],
				sender="soporte@grintsys.com",
				subject=f"[GRINTSYS Soporte] Tu código de verificación: {otp_code}",
				message=message_html,
				delayed=False,
			)
		except Exception:
			frappe.log_error(title="Public Portal OTP Email Error", message=frappe.get_traceback())

	return {
		"sent": True,
		"message": "Si tu correo tiene tickets o empresas autorizadas, te hemos enviado un código de verificación de 6 dígitos (válido por 10 minutos).",
	}


@frappe.whitelist(allow_guest=True)
def verify_portal_otp(email: str = None, otp_code: str = None):
	"""Verify 6-digit OTP and issue a 30-minute scoped portal session token."""
	_enforce_rate_limit("verify_otp", limit=15, window_seconds=900)

	email = (email or "").strip().lower()
	otp_code = re.sub(r"\s+", "", str(otp_code or ""))

	if not email or not otp_code or len(otp_code) != 6 or not otp_code.isdigit():
		frappe.throw(_("Ingresa un código válido de 6 dígitos."))

	cache = frappe.cache()
	otp_key = f"hd_portal_otp:{email}"
	stored = cache.get_value(otp_key)
	if not isinstance(stored, dict) or not stored.get("hash"):
		frappe.throw(_("El código expiró o no es válido. Solicita un nuevo código."))

	attempts = int(stored.get("attempts") or 0)
	if attempts >= OTP_MAX_ATTEMPTS:
		cache.delete_value(otp_key)
		frappe.throw(_("Demasiados intentos fallidos. Solicita un nuevo código."))

	expected_hash = stored["hash"]
	if not hmac.compare_digest(_hash_otp(email, otp_code), expected_hash):
		stored["attempts"] = attempts + 1
		cache.set_value(otp_key, stored, expires_in_sec=OTP_TTL_SECONDS)
		frappe.throw(_("Código incorrecto. Verifica el correo e intenta nuevamente."))

	# Single-use OTP: consume immediately and create 30-min session
	cache.delete_value(otp_key)
	session_token = secrets.token_urlsafe(32)
	cache.set_value(
		f"hd_portal_sess:{session_token}",
		{"email": email},
		expires_in_sec=SESSION_TTL_SECONDS,
	)

	listing = list_portal_tickets(session_token=session_token, status_filter="active")
	return {
		"session_token": session_token,
		"email": email,
		"authorized_customers": listing["authorized_customers"],
		"counts": listing["counts"],
		"tickets": listing["tickets"],
	}


@frappe.whitelist(allow_guest=True)
def list_portal_tickets(
	session_token: str = None,
	status_filter: str = "active",
	customer_filter: str = None,
	search: str = None,
):
	"""List tickets scoped strictly to the OTP-verified email + authorized ERPNext Customers."""
	_enforce_rate_limit("list_tickets", limit=60, window_seconds=600)

	email = _get_session_email(session_token)
	if not email:
		frappe.throw(_("Tu sesión de consulta expiró. Solicita un nuevo código de verificación."), frappe.PermissionError)

	authorized_customers = _get_authorized_customers_for_email(email)
	customer_filter = (customer_filter or "").strip()
	search = (search or "").strip()

	params = {"email": email}
	if authorized_customers:
		params["customers"] = tuple(authorized_customers)
		scope_sql = "(LOWER(IFNULL(raised_by, '')) = %(email)s OR IFNULL(cliente_erp, '') IN %(customers)s)"
	else:
		scope_sql = "LOWER(IFNULL(raised_by, '')) = %(email)s"

	extra_clauses = [scope_sql]
	if customer_filter:
		if customer_filter not in authorized_customers:
			frappe.throw(_("No tienes permiso para consultar ese cliente."), frappe.PermissionError)
		extra_clauses.append("IFNULL(cliente_erp, '') = %(customer_filter)s")
		params["customer_filter"] = customer_filter

	if search:
		extra_clauses.append("(name LIKE %(search)s OR subject LIKE %(search)s)")
		params["search"] = f"%{search}%"

	base_where = " AND ".join(extra_clauses)

	# Compute counts for tabs (active / resolved / all)
	count_rows = frappe.db.sql(
		f"""
		SELECT
			SUM(CASE WHEN status IN ('Open', 'Replied') THEN 1 ELSE 0 END) AS active_cnt,
			SUM(CASE WHEN status IN ('Resolved', 'Closed') THEN 1 ELSE 0 END) AS resolved_cnt,
			COUNT(*) AS all_cnt
		FROM `tabHD Ticket`
		WHERE {base_where}
		""",
		params,
		as_dict=True,
	)
	c_row = count_rows[0] if count_rows else {}
	counts = {
		"active": int(c_row.get("active_cnt") or 0),
		"resolved": int(c_row.get("resolved_cnt") or 0),
		"all": int(c_row.get("all_cnt") or 0),
	}

	status_sql = ""
	if status_filter == "active":
		status_sql = " AND status IN ('Open', 'Replied')"
	elif status_filter == "resolved":
		status_sql = " AND status IN ('Resolved', 'Closed')"

	rows = frappe.db.sql(
		f"""
		SELECT name, subject, status, ticket_type, IFNULL(cliente_erp, '') AS cliente_erp, creation, modified, raised_by
		FROM `tabHD Ticket`
		WHERE {base_where}{status_sql}
		ORDER BY modified DESC
		LIMIT 100
		""",
		params,
		as_dict=True,
	)

	tickets = []
	for r in rows:
		tickets.append(
			{
				"ticket_id": str(r.name),
				"subject": r.subject or "",
				"status": r.status or "Open",
				"status_label": STATUS_LABELS_ES.get(r.status, r.status),
				"ticket_type": r.ticket_type or "",
				"cliente_erp": r.cliente_erp or "",
				"creation": str(r.creation)[:16],
				"modified": str(r.modified)[:16],
				"tracking_token": get_ticket_tracking_token(r),
			}
		)

	return {
		"email": email,
		"authorized_customers": authorized_customers,
		"counts": counts,
		"tickets": tickets,
	}


@frappe.whitelist(allow_guest=True)
def lookup_public_tickets(email: str = None, ticket_id: str = None, token: str = None, session_token: str = None):
	"""Return sanitized detail for a single ticket when authorized by signed token OR valid OTP session."""
	_enforce_rate_limit("lookup_ticket", limit=40, window_seconds=600)

	ticket_id = str(ticket_id).strip().lstrip("#") if ticket_id is not None else ""
	token = (token or "").strip()

	if not ticket_id or (not token and not session_token):
		frappe.throw(_("Por seguridad, ingresa con tu código de verificación o abre el enlace directo del ticket."))

	if not frappe.db.exists("HD Ticket", ticket_id):
		frappe.throw(_("Enlace no válido o ticket no encontrado."))

	doc = frappe.get_doc("HD Ticket", ticket_id)
	if not _can_access_ticket(doc, token=token, session_token=session_token):
		frappe.throw(_("Enlace no válido o sin permiso para visualizar este ticket."))

	return {
		"mode": "detail",
		"ticket": {
			"ticket_id": str(doc.name),
			"subject": doc.subject,
			"status": doc.status,
			"status_label": STATUS_LABELS_ES.get(doc.status, doc.status),
			"priority": doc.priority or "",
			"ticket_type": doc.ticket_type or "",
			"cliente_erp": doc.get("cliente_erp") or "",
			"creation": str(doc.creation),
			"modified": str(doc.modified),
			"description": sanitize_html(doc.description or "", always_sanitize=True),
			"has_attachment": bool(doc.attachment),
			"tracking_token": get_ticket_tracking_token(doc),
			"messages": _get_public_messages(doc.name),
		},
	}


@frappe.whitelist(allow_guest=True)
def reply_public_ticket(
	ticket_id: str,
	message: str = "",
	email: str = None,
	token: str = None,
	session_token: str = None,
	screenshot_name: str = None,
	screenshot_data: str = None,
):
	"""Append a client reply to an existing HD Ticket when authorized by signed token OR valid OTP session."""
	_enforce_rate_limit("reply_ticket", limit=10, window_seconds=3600)

	ticket_id = str(ticket_id or "").strip().lstrip("#")
	message = (message or "").strip()

	if not ticket_id or (not token and not session_token) or not frappe.db.exists("HD Ticket", ticket_id):
		frappe.throw(_("Enlace no válido o ticket no encontrado."))

	if not message and not screenshot_data:
		frappe.throw(_("Escribe un mensaje o adjunta una captura antes de enviar."))

	if len(message) > MAX_LEN_MESSAGE:
		frappe.throw(_("El mensaje no puede superar {0} caracteres.").format(MAX_LEN_MESSAGE))

	doc = frappe.get_doc("HD Ticket", ticket_id)
	if not _can_access_ticket(doc, token=token, session_token=session_token):
		frappe.throw(_("No tienes permiso para responder a este ticket."))

	sess_email = _get_session_email(session_token)
	sender_email = sess_email or doc.raised_by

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
			"sender": sender_email,
			"subject": f"Re: {doc.subject}",
			"content": safe_msg,
			"status": "Linked",
		}
	)
	comm.insert(ignore_permissions=True)

	if doc.status in ("Replied", "Resolved", "Closed"):
		frappe.db.set_value("HD Ticket", doc.name, "status", "Open")
		doc.status = "Open"

	frappe.db.commit()

	return {
		"ticket_id": str(doc.name),
		"status": doc.status,
		"status_label": STATUS_LABELS_ES.get(doc.status, doc.status),
		"messages": _get_public_messages(doc.name),
	}
