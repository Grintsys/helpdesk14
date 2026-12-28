import difflib
import json
import re
import unicodedata

import frappe
from frappe import _
from frappe.utils import flt, strip_html

LEGAL_SUFFIXES = re.compile(
	r"\b(s\.?\s*de\s*r\.?\s*l\.?(?:\s*de\s*c\.?\s*v\.?)?|s\.?\s*a\.?(?:\s*de\s*c\.?\s*v\.?)?|ltda\.?|inc\.?|llc\.?|corp\.?)\b",
	re.IGNORECASE,
)


def _normalize_name(text: str) -> str:
	if not text:
		return ""
	nfkd = unicodedata.normalize("NFKD", str(text))
	ascii_txt = "".join(ch for ch in nfkd if not unicodedata.combining(ch))
	cleaned = LEGAL_SUFFIXES.sub(" ", ascii_txt.lower())
	cleaned = re.sub(r"[^a-z0-9\s]+", " ", cleaned)
	return re.sub(r"\s+", " ", cleaned).strip()


def _extract_company_hint(subject: str, description_html: str) -> str:
	plain = strip_html(description_html or "")
	m = re.search(r"Empresa\s*:\s*([^\n\r]+)", plain, re.IGNORECASE)
	if m:
		val = m.group(1).strip()
		val = re.split(r"\bSolicitante\s*:", val, maxsplit=1, flags=re.IGNORECASE)[0].strip()
		if val:
			return val
	m2 = re.match(r"^\s*\[([^\]]{2,100})\]", subject or "")
	if m2:
		return m2.group(1).strip()
	return ""


def _score_customer_match(query_norm: str, candidate_norm: str) -> float:
	if not query_norm or not candidate_norm:
		return 0.0
	if query_norm == candidate_norm:
		return 1.0
	seq_ratio = difflib.SequenceMatcher(None, query_norm, candidate_norm).ratio()
	q_tokens = set(query_norm.split())
	c_tokens = set(candidate_norm.split())
	token_overlap = 0.0
	if q_tokens and c_tokens:
		# Best fuzzy match for each query token against candidate tokens
		per_tok = []
		for qt in q_tokens:
			best = max(difflib.SequenceMatcher(None, qt, ct).ratio() for ct in c_tokens)
			per_tok.append(best)
		token_overlap = sum(per_tok) / len(per_tok)
	substring_bonus = 0.12 if (len(query_norm) >= 4 and (query_norm in candidate_norm or candidate_norm in query_norm)) else 0.0
	return min(1.0, max(seq_ratio, token_overlap * 0.92) + substring_bonus)


def _find_contact_customer(email: str) -> str | None:
	email = (email or "").strip().lower()
	if not email:
		return None
	contacts = frappe.db.sql(
		"""
		SELECT DISTINCT c.name
		FROM `tabContact` c
		LEFT JOIN `tabContact Email` ce ON ce.parent = c.name
		WHERE LOWER(IFNULL(c.email_id, '')) = %s OR LOWER(IFNULL(ce.email_id, '')) = %s
		""",
		(email, email),
		as_dict=True,
	)
	if not contacts:
		return None
	links = frappe.get_all(
		"Dynamic Link",
		filters={
			"parenttype": "Contact",
			"parent": ["in", [c.name for c in contacts]],
			"link_doctype": "Customer",
		},
		pluck="link_name",
		ignore_permissions=True,
	)
	unique = sorted({c for c in links if c})
	return unique[0] if len(unique) == 1 else None


def _get_top_customer_candidates(company_hint: str, limit: int = 15) -> list[dict]:
	customers = frappe.get_all(
		"Customer",
		filters={"disabled": 0},
		fields=["name", "customer_name"],
		limit_page_length=500,
		ignore_permissions=True,
	)
	if not customers:
		return []

	q_norm = _normalize_name(company_hint)
	if not q_norm:
		return [{"name": c.name, "customer_name": c.customer_name or c.name, "score": 0.0} for c in customers[:limit]]

	scored = []
	for c in customers:
		s1 = _score_customer_match(q_norm, _normalize_name(c.name))
		s2 = _score_customer_match(q_norm, _normalize_name(c.customer_name or ""))
		score = max(s1, s2)
		scored.append({"name": c.name, "customer_name": c.customer_name or c.name, "score": round(score, 3)})

	scored.sort(key=lambda x: x["score"], reverse=True)
	return scored[:limit]


def _extract_json_object(text: str) -> dict | None:
	if not text:
		return None
	raw = text.strip()
	raw = re.sub(r"^```(?:json)?\s*", "", raw, flags=re.IGNORECASE)
	raw = re.sub(r"\s*```$", "", raw)
	start = raw.find("{")
	end = raw.rfind("}")
	if start == -1 or end == -1 or end <= start:
		return None
	try:
		parsed = json.loads(raw[start : end + 1])
		return parsed if isinstance(parsed, dict) else None
	except Exception:
		return None


def _call_gemini_classifier(
	subject: str,
	plain_desc: str,
	company_hint: str,
	raised_by: str,
	customer_candidates: list[dict],
	service_types: list[str],
	ticket_types: list[str],
	priorities: list[str],
) -> dict | None:
	try:
		from leaf_ai.providers import get_provider
	except ImportError:
		return None

	if not frappe.db.exists("DocType", "Leaf AI Settings"):
		return None

	settings = frappe.get_single("Leaf AI Settings")
	if not getattr(settings, "enabled", 0):
		return None

	provider = get_provider(settings)

	system_prompt = (
		"Eres el clasificador automático de tickets de HelpDesk para GRINTSYS (LEAF ERP en Honduras). "
		"Tu trabajo es devolver ÚNICAMENTE un objeto JSON válido (sin texto adicional ni markdown) con la pre-clasificación del ticket. "
		"Si el cliente escribió mal el nombre de su empresa (errores de ortografía, abreviaturas, palabras faltantes), "
		"elige el cliente exacto más parecido de la lista de candidatos proporcionada SOLO si estás razonablemente seguro (confianza >= 0.60); "
		"si ninguno corresponde, devuelve null en cliente_erp."
	)

	user_prompt = json.dumps(
		{
			"ticket": {
				"asunto": subject,
				"empresa_escrita_por_cliente": company_hint,
				"correo_solicitante": raised_by,
				"descripcion": plain_desc[:2500],
			},
			"clientes_candidatos_erp": [
				{"name": c["name"], "customer_name": c["customer_name"], "similitud_texto": c["score"]}
				for c in customer_candidates
			],
			"tipos_de_servicio_validos": service_types,
			"tipos_de_ticket_validos": ticket_types,
			"prioridades_validas": priorities,
			"formato_respuesta_json": {
				"cliente_erp": "exacto campo 'name' de clientes_candidatos_erp o null",
				"cliente_confidence": "número entre 0.0 y 1.0",
				"razon_cliente": "breve explicación en español de por qué se eligió ese cliente",
				"tipo_servicio": "exacto de tipos_de_servicio_validos o null",
				"ticket_type": "exacto de tipos_de_ticket_validos o null",
				"priority": "exacto de prioridades_validas o null",
				"peso_ticket": "número entre 1.0 (simple) y 5.0 (crítico/complejo)",
				"resumen_ia": "resumen técnico de 1-2 líneas en español para el agente de soporte",
			},
		},
		ensure_ascii=False,
	)

	resp = provider.chat(
		messages=[{"role": "user", "content": user_prompt}],
		system_prompt=system_prompt,
	)
	return _extract_json_object(resp.text)


def classify_ticket(ticket_name: str, force: bool = False) -> dict:
	"""Pre-classify an HD Ticket using fuzzy Customer matching + Leaf AI (Gemini). All fields remain editable."""
	if not ticket_name or not frappe.db.exists("HD Ticket", ticket_name):
		return {"status": "not_found"}

	doc = frappe.get_doc("HD Ticket", ticket_name)
	subject = doc.subject or ""
	plain_desc = strip_html(doc.description or "").strip()
	company_hint = _extract_company_hint(subject, doc.description or "")

	# 1. Candidates from ERPNext Customer + Contact lookup
	contact_customer = _find_contact_customer(doc.raised_by)
	candidates = _get_top_customer_candidates(company_hint, limit=15)
	if contact_customer and not any(c["name"] == contact_customer for c in candidates):
		cname = frappe.db.get_value("Customer", contact_customer, "customer_name") or contact_customer
		candidates.insert(0, {"name": contact_customer, "customer_name": cname, "score": 0.99})

	service_types = (
		frappe.get_all(
			"Etiqueta",
			filters={"categoria": "Tipo de Servicio", "activo": 1},
			pluck="name",
			ignore_permissions=True,
		)
		if frappe.db.exists("DocType", "Etiqueta")
		else []
	)
	ticket_types = frappe.get_all("HD Ticket Type", pluck="name", ignore_permissions=True)
	priorities = frappe.get_all("HD Ticket Priority", pluck="name", ignore_permissions=True)

	# 2. Ask Gemini via leaf_ai (with fuzzy fallback if AI unavailable)
	ai_result = None
	used_ai = False
	try:
		ai_result = _call_gemini_classifier(
			subject=subject,
			plain_desc=plain_desc,
			company_hint=company_hint,
			raised_by=doc.raised_by or "",
			customer_candidates=candidates,
			service_types=service_types,
			ticket_types=ticket_types,
			priorities=priorities,
		)
		if ai_result:
			used_ai = True
	except Exception:
		frappe.log_error(title="HelpDesk AI Classifier Warning", message=frappe.get_traceback())

	updates = {}
	matched_customer = None
	confidence = 0.0
	razon_cliente = ""
	resumen_ia = ""

	if ai_result:
		cand_cust = (ai_result.get("cliente_erp") or "").strip()
		confidence = flt(ai_result.get("cliente_confidence") or 0)
		razon_cliente = (ai_result.get("razon_cliente") or "").strip()
		resumen_ia = (ai_result.get("resumen_ia") or "").strip()

		if cand_cust and confidence >= 0.55 and frappe.db.exists("Customer", cand_cust):
			matched_customer = cand_cust

		cand_srv = (ai_result.get("tipo_servicio") or "").strip()
		if (force or not doc.get("tipo_servicio")) and cand_srv in service_types:
			updates["tipo_servicio"] = cand_srv

		cand_tt = (ai_result.get("ticket_type") or "").strip()
		if (force or not doc.get("ticket_type")) and cand_tt in ticket_types:
			updates["ticket_type"] = cand_tt

		cand_pri = (ai_result.get("priority") or "").strip()
		if (force or not doc.get("priority")) and cand_pri in priorities:
			updates["priority"] = cand_pri

		cand_peso = flt(ai_result.get("peso_ticket") or 0)
		if (force or flt(doc.get("peso_ticket") or 0) in (0.0, 1.0)) and 1.0 <= cand_peso <= 5.0:
			updates["peso_ticket"] = round(cand_peso, 2)

	# Fallback fuzzy match if AI didn't match a customer
	if not matched_customer:
		if contact_customer:
			matched_customer = contact_customer
			confidence = 0.99
			razon_cliente = "Coincidencia exacta por correo en Contact vinculado al Cliente."
		elif candidates and candidates[0]["score"] >= 0.62:
			matched_customer = candidates[0]["name"]
			confidence = candidates[0]["score"]
			razon_cliente = f"Coincidencia aproximada por nombre ({int(confidence * 100)}%)"

	if matched_customer and (force or not doc.get("cliente_erp")):
		updates["cliente_erp"] = matched_customer

	if updates:
		frappe.db.set_value("HD Ticket", doc.name, updates, update_modified=False)

	# Add an internal private agent note (never shown to public portal clients)
	note_lines = [
		f"<strong>🤖 Pre-clasificación automática ({'Leaf AI · Gemini' if used_ai else 'Coincidencia de texto'})</strong>"
	]
	if company_hint:
		note_lines.append(f"• <strong>Empresa escrita por cliente:</strong> {frappe.utils.escape_html(company_hint)}")
	if updates.get("cliente_erp"):
		pct = f"{int(round(confidence * 100))}%" if confidence else ""
		extra = f" ({pct} — {frappe.utils.escape_html(razon_cliente)})" if razon_cliente else (f" ({pct})" if pct else "")
		note_lines.append(f"• <strong>Cliente asignado:</strong> {frappe.utils.escape_html(updates['cliente_erp'])}{extra}")
	if updates.get("tipo_servicio"):
		note_lines.append(f"• <strong>Tipo de Servicio:</strong> {frappe.utils.escape_html(updates['tipo_servicio'])}")
	if updates.get("ticket_type"):
		note_lines.append(f"• <strong>Categoría:</strong> {frappe.utils.escape_html(updates['ticket_type'])}")
	if updates.get("peso_ticket"):
		note_lines.append(f"• <strong>Peso sugerido:</strong> {updates['peso_ticket']}")
	if resumen_ia:
		note_lines.append(f"• <strong>Resumen IA:</strong> {frappe.utils.escape_html(resumen_ia)}")
	note_lines.append("<em style='color:#64748b;font-size:12px;'>Todos estos campos son sugerencias editables manualmente.</em>")

	try:
		frappe.get_doc(
			{
				"doctype": "Comment",
				"comment_type": "Comment",
				"reference_doctype": "HD Ticket",
				"reference_name": str(doc.name),
				"content": "<br>".join(note_lines),
			}
		).insert(ignore_permissions=True)
	except Exception:
		frappe.log_error(title="HelpDesk AI Note Warning", message=frappe.get_traceback())

	frappe.db.commit()
	return {"status": "ok", "used_ai": used_ai, "updates": updates, "confidence": confidence, "resumen_ia": resumen_ia}


def classify_ticket_job(ticket_name: str):
	"""Background worker entry point for automatic ticket pre-classification."""
	classify_ticket(ticket_name, force=False)


@frappe.whitelist()
def reclassify_ticket_now(ticket_name: str):
	"""Allow agents/admins to trigger AI pre-classification manually from the HD Ticket form."""
	if not frappe.has_permission("HD Ticket", "write", ticket_name):
		frappe.throw(_("No tienes permisos para modificar este ticket."), frappe.PermissionError)
	return classify_ticket(ticket_name, force=True)
