"""Send a text message to a Lark group: same Lark app as fn (tenant token + /im/v1/messages)."""

import json

import frappe
import requests

from erpnext.config.config import config

TOKEN_CACHE_KEY = "lark_tenant_access_token"


def is_configured():
	return bool(config.LARK_APP_ID and config.LARK_APP_SECRET)


def send_group_text(chat_id, text):
	"""Post `text` to the Lark group `chat_id` (oc_...). The app's bot must be in that group."""
	data = _post(
		"/im/v1/messages",
		params={"receive_id_type": "chat_id"},
		headers={"Authorization": f"Bearer {_tenant_token()}"},
		json={"receive_id": chat_id, "msg_type": "text", "content": json.dumps({"text": text})},
	)
	return data.get("data")


@frappe.whitelist(methods=["POST"])
def send_group_message(text):
	"""For client scripts: post `text` to the Lark group of Selling Settings in the background.

	Administrator / Developer only. The group is fixed on the server (the client can't pick another chat).
	frappe.xcall("erpnext.utilities.lark.send_group_message", {text: "..."})
	"""
	frappe.only_for(("Administrator", "Developer"))
	text = (text or "").strip()
	if not text:
		frappe.throw(frappe._("Nội dung thông báo trống"))
	if not is_configured():
		frappe.throw(frappe._("Chưa cấu hình Lark (lark_app_id / lark_app_secret)"))
	chat_id = frappe.db.get_single_value("Selling Settings", "order_tier_voucher_lark_chat_id")
	if not chat_id:
		frappe.throw(frappe._("Chưa điền Lark Group Chat ID trong Selling Settings"))
	frappe.enqueue(
		"erpnext.utilities.lark.send_group_message_job",
		queue="short",
		chat_id=chat_id,
		text=f"{text[:4000]}\n— {frappe.utils.get_fullname(frappe.session.user)}",
	)


def send_group_message_job(chat_id, text):
	try:
		send_group_text(chat_id, text)
	except Exception:
		frappe.log_error(title="Lark: client group message")


def _tenant_token():
	token = frappe.cache.get_value(TOKEN_CACHE_KEY)
	if token:
		return token
	data = _post(
		"/auth/v3/tenant_access_token/internal",
		json={"app_id": config.LARK_APP_ID, "app_secret": config.LARK_APP_SECRET},
	)
	token = data["tenant_access_token"]
	# Lark tokens last ~2h; refresh 5 minutes early, as fn does.
	frappe.cache.set_value(
		TOKEN_CACHE_KEY, token, expires_in_sec=max(int(data.get("expire", 7200)) - 300, 60)
	)
	return token


def _post(path, **kwargs):
	endpoint = (config.LARK_API_ENDPOINT or "https://open.larksuite.com").rstrip("/")
	base_url = endpoint if endpoint.endswith("/open-apis") else f"{endpoint}/open-apis"
	response = requests.post(f"{base_url}{path}", timeout=15, **kwargs)
	response.raise_for_status()
	data = response.json()
	if data.get("code") != 0:
		raise Exception(f"Lark {path}: {data.get('code')} {data.get('msg')}")
	return data
