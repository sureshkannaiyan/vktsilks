"""MSG91 campaign delivery adapters for approved DLT SMS and WhatsApp templates."""
from datetime import datetime
import httpx
from sqlalchemy.orm import Session
from ..config import settings
from ..models_platform import OutboundMessage

def _log(db, channel, recipient, template_id, status, request_id="", error=""):
    row=OutboundMessage(channel=channel, recipient=recipient, template_id=template_id or "",
        status=status, provider_request_id=request_id or "", error_message=error[:500])
    db.add(row); db.commit(); db.refresh(row)
    return row

def send_sms_campaign(db: Session, *, recipient: str, message: str, template_id: str | None = None, created_by: int | None = None) -> dict:
    from .msg91 import normalize_indian_mobile
    mobile=normalize_indian_mobile(recipient)
    selected=(template_id or settings.msg91_sms_campaign_template_id or "").strip()
    if not settings.msg91_enabled or not settings.msg91_authkey:
        raise RuntimeError("MSG91 SMS is not enabled or configured.")
    if not selected:
        raise RuntimeError("Configure an approved MSG91 DLT SMS campaign template ID.")
    if not mobile:
        raise ValueError("A valid Indian mobile number is required.")
    payload={"template_id":selected,"short_url":"0","recipients":[{"mobiles":mobile,"VAR1":message[:1000]}]}
    try:
        response=httpx.post(settings.msg91_sms_url,headers={"accept":"application/json","authkey":settings.msg91_authkey,"content-type":"application/json"},json=payload,timeout=settings.msg91_timeout_seconds)
        response.raise_for_status(); data=response.json() if response.content else {}
        if isinstance(data,dict) and data.get("type")=="error": raise RuntimeError("MSG91 rejected SMS request")
        rid=str(data.get("message","")) if isinstance(data,dict) else ""
        _log(db,"sms",mobile,selected,"accepted",rid)
        return {"status":"accepted","provider_request_id":rid,"template_id":selected}
    except Exception as exc:
        _log(db,"sms",mobile,selected,"failed",error=type(exc).__name__)
        raise

def send_whatsapp_template(db: Session, *, recipient: str, template_name: str, language: str="en", variables: list[str] | None=None, created_by: int | None=None) -> dict:
    from .msg91 import normalize_indian_mobile
    mobile=normalize_indian_mobile(recipient)
    if not settings.msg91_whatsapp_enabled or not settings.msg91_authkey or not settings.msg91_whatsapp_integrated_number:
        raise RuntimeError("MSG91 WhatsApp is not enabled or configured.")
    if not mobile or not template_name.strip() or not language.strip():
        raise ValueError("Valid mobile, approved template name and language are required.")
    components={}
    for i,value in enumerate(variables or [],start=1):
        components[f"body_{i}"]={"type":"text","value":str(value)[:1024]}
    payload={"integrated_number":settings.msg91_whatsapp_integrated_number,"content_type":"template","payload":{"type":"template","template":{"name":template_name.strip(),"language":{"code":language.strip(),"policy":"deterministic"},"to_and_components":[{"to":[mobile],"components":components}]}}}
    try:
        response=httpx.post(settings.msg91_whatsapp_url,headers={"accept":"application/json","authkey":settings.msg91_authkey,"content-type":"application/json"},json=payload,timeout=settings.msg91_timeout_seconds)
        response.raise_for_status(); data=response.json() if response.content else {}
        if isinstance(data,dict) and (data.get("hasError") or data.get("status")=="error"): raise RuntimeError("MSG91 rejected WhatsApp request")
        rid=str(data.get("request_id","")) if isinstance(data,dict) else ""
        _log(db,"whatsapp",mobile,template_name,"accepted",rid)
        return {"status":"accepted","provider_request_id":rid,"template_id":template_name}
    except Exception as exc:
        _log(db,"whatsapp",mobile,template_name,"failed",error=type(exc).__name__)
        raise
