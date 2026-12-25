import frappe
class BaseConfig: 
    """
    Load environment variable
    """
    DEFAULT_MAIL_OWNER : str = frappe.conf.get("default_mail_lead_owner")
    DATE_ASSIGN_LEAD_OWNER : str = "2025-06-15T14:00:00+00:00"
    STRINGEE_API_KEY_SID: str = frappe.conf.get("stringee_api_key_sid")
    STRINGEE_API_KEY_SECRET: str = frappe.conf.get("stringee_api_key_secret")
    PRIORITY_BEARER_TOKEN: str = frappe.conf.get("priority_bearer_token")
    PRIORITY_BASE_URL: str = frappe.conf.get("priority_base_url")
    FN_BEARER_TOKEN: str = frappe.conf.get("fn_bearer_token")
    FN_BASE_URL: str = frappe.conf.get("fn_base_url")
    VBOT_BASE_URL: str = frappe.conf.get("vbot_base_url")
    CC_API_KEY: str = frappe.conf.get("cc_api_key")
    HARAVAN_TOKEN: str = frappe.conf.get("haravan_token")
    COMPRESSOR_SERVICE_URL: str = frappe.conf.get("compressor_service_url")
    COMPRESSOR_SERVICE_API_KEY: str = frappe.conf.get("compressor_service_api_key")
    LARK_APP_ID: str = frappe.conf.get("lark_app_id")
    LARK_APP_SECRET: str = frappe.conf.get("lark_app_secret")
    LARK_API_ENDPOINT: str = frappe.conf.get("lark_api_endpoint")

config = BaseConfig()
