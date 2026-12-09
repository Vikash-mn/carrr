"""Provider adapters for booking SMS and email delivery."""
from dataclasses import dataclass
from html import escape
import ipaddress
import http.client
import json
import re
import socket
import ssl
from urllib.parse import urlsplit

from backend.config import Settings


@dataclass(frozen=True)
class DeliveryReceipt:
    provider_message_id: str | None = None


class DeliveryError(Exception):
    def __init__(self, safe_message: str, *, retryable: bool = False, unknown: bool = False):
        super().__init__(safe_message)
        self.safe_message = safe_message
        self.retryable = retryable
        self.unknown = unknown


class SmsProvider:
    """Small provider contract so another SMS vendor can be added without changing queue code."""

    def send_template(self, settings: Settings, phone: str, template_id: str, variables: dict[str, str]) -> DeliveryReceipt:
        raise NotImplementedError


def request_provider_json(
    hostname: str,
    path: str,
    body: bytes,
    headers: dict[str, str],
    *,
    connect_timeout: int = 5,
    response_timeout: int = 15,
    max_response_bytes: int = 64 * 1024,
) -> tuple[int, bytes]:
    """Make one JSON request to an approved provider over a validated, pinned HTTPS address."""
    if hostname not in {"control.msg91.com", "graph.facebook.com"}:
        raise DeliveryError("Provider endpoint is not approved.")
    parsed_path = urlsplit(path)
    allowed_path = (
        (hostname == "control.msg91.com" and path == "/api/v5/flow")
        or (hostname == "graph.facebook.com" and re.fullmatch(r"/v\d+\.\d+/\d{5,32}/messages", path) is not None)
    )
    if (
        not allowed_path
        or parsed_path.path != path
        or parsed_path.netloc
        or parsed_path.query
        or parsed_path.fragment
    ):
        raise DeliveryError("Provider request path is invalid.")

    try:
        answers = socket.getaddrinfo(hostname, 443, type=socket.SOCK_STREAM)
        addresses = list(dict.fromkeys(answer[4][0] for answer in answers))
        for address in addresses:
            ip = ipaddress.ip_address(address)
            if not ip.is_global or getattr(ip, "ipv4_mapped", None) is not None:
                raise DeliveryError("Provider resolved to a non-public network address.")
        if not addresses:
            raise DeliveryError("Provider address could not be safely resolved.", retryable=True)
    except DeliveryError:
        raise
    except (OSError, ValueError):
        raise DeliveryError("Provider address could not be safely resolved.", retryable=True) from None

    connection = None
    for address in addresses:
        candidate = _PinnedHTTPSConnection(hostname, address, connect_timeout=connect_timeout)
        try:
            candidate.connect()
        except (OSError, TimeoutError, http.client.HTTPException, ssl.SSLError):
            candidate.close()
            continue
        connection = candidate
        break
    if connection is None:
        raise DeliveryError("Provider connection could not be established.", retryable=True)

    try:
        connection.request("POST", path, body=body, headers=headers)
        if connection.sock is not None:
            connection.sock.settimeout(response_timeout)
        response = connection.getresponse()
        return response.status, response.read(max_response_bytes + 1)
    except (OSError, TimeoutError, http.client.HTTPException, ssl.SSLError):
        raise DeliveryError("Provider delivery outcome could not be confirmed.", unknown=True) from None
    finally:
        connection.close()


class Msg91Provider(SmsProvider):
    def send_template(self, settings: Settings, phone: str, template_id: str, variables: dict[str, str]) -> DeliveryReceipt:
        if not settings.msg91_auth_key or not settings.msg91_sender_id or not template_id:
            raise DeliveryError("MSG91 credentials, sender ID, or approved template are not configured.")
        try:
            endpoint = urlsplit(settings.msg91_api_url.strip())
            endpoint_port = endpoint.port
        except ValueError:
            raise DeliveryError("MSG91 endpoint is not an approved provider destination.") from None
        if (
            endpoint.scheme != "https"
            or endpoint.hostname != "control.msg91.com"
            or endpoint_port not in {None, 443}
            or endpoint.path != "/api/v5/flow"
            or endpoint.username is not None
            or endpoint.password is not None
            or endpoint.query
            or endpoint.fragment
        ):
            raise DeliveryError("MSG91 endpoint is not an approved provider destination.")

        recipient = {"mobiles": "".join(character for character in phone if character.isdigit())}
        recipient.update({name: value[:40] for name, value in variables.items()})
        body = json.dumps({"template_id": template_id, "short_url": 0, "recipients": [recipient]}).encode("utf-8")
        response_status, response_body = request_provider_json(
            "control.msg91.com",
            endpoint.path,
            body,
            {
                "Host": "control.msg91.com",
                "authkey": settings.msg91_auth_key,
                "accept": "application/json",
                "Content-Type": "application/json",
            },
        )

        if response_status < 200 or response_status >= 300:
            # Do not follow redirects: they can change the destination receiving the auth key.
            raise DeliveryError(
                f"MSG91 rejected the SMS request (HTTP {response_status}).",
                retryable=response_status == 429,
                unknown=response_status >= 500,
            )
        if len(response_body) > 64 * 1024:
            raise DeliveryError("MSG91 returned an oversized response; delivery outcome is unknown.", unknown=True)
        try:
            provider_response = json.loads(response_body.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            raise DeliveryError("MSG91 returned an unreadable response; delivery outcome is unknown.", unknown=True) from None

        if not isinstance(provider_response, dict) or provider_response.get("type") != "success":
            raise DeliveryError("MSG91 did not confirm SMS acceptance.")
        message_id = provider_response.get("message")
        return DeliveryReceipt(str(message_id)[:120] if message_id else None)


SMS_PROVIDERS: dict[str, type[SmsProvider]] = {"msg91": Msg91Provider}


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    """Connect to the address already validated while retaining TLS hostname checks."""

    def __init__(self, hostname: str, address: str, *, connect_timeout: int):
        super().__init__(hostname, port=443, timeout=connect_timeout, context=ssl.create_default_context())
        self._pinned_address = address

    def connect(self) -> None:
        raw_socket = socket.create_connection((self._pinned_address, self.port), timeout=self.timeout)
        try:
            self.sock = self._context.wrap_socket(raw_socket, server_hostname=self.host)
        except Exception:
            raw_socket.close()
            raise


def send_sms_template(settings: Settings, phone: str, template_id: str, variables: dict[str, str]) -> DeliveryReceipt:
    provider_type = SMS_PROVIDERS.get(settings.sms_provider.lower())
    if provider_type is None:
        raise DeliveryError("Configured SMS provider is not supported.")
    return provider_type().send_template(settings, phone, template_id, variables)


def render_booking_email(payload: dict[str, object]) -> tuple[str, str, str]:
    event_type = str(payload.get("event_type", "booking_received"))
    event_titles = {
        "booking_received": "Booking request received",
        "booking_confirmed": "Booking confirmed",
        "booking_handed_over": "Vehicle handed over",
        "booking_rejected": "Booking request update",
        "booking_cancelled": "Booking cancelled",
        "booking_modified": "Booking details updated",
        "booking_status_changed": "Booking status updated",
        "pickup_reminder": "Pickup reminder",
        "return_reminder": "Return reminder",
    }
    subject = f"{event_titles.get(event_type, 'Booking update')} · {payload.get('booking_reference', 'Catrent')}"
    customer = str(payload.get("customer_name") or "Customer")
    reference = str(payload.get("booking_reference") or "")
    car = str(payload.get("car_name") or "Your selected car")
    pickup = str(payload.get("pickup_datetime") or "")
    returns = str(payload.get("return_datetime") or "")
    location = str(payload.get("pickup_location") or "")
    status = str(payload.get("status") or "pending").replace("_", " ").title()
    payment_status = str(payload.get("payment_status") or "not_recorded").replace("_", " ").title()
    rental_amount = str(payload.get("rental_amount") or "").strip()
    security_deposit = str(payload.get("security_deposit") or "").strip()
    total = str(payload.get("total_amount") or "").strip()
    remarks = str(payload.get("customer_safe_remarks") or "")
    support_phone = str(payload.get("support_phone") or "")
    support_email = str(payload.get("support_email") or "")
    tracking_url = str(payload.get("tracking_url") or "")
    instructions = str(payload.get("instructions") or "Please contact Catrent if you need help with this booking.")
    handover_notice = ""
    if event_type == "booking_confirmed":
        handover_notice = (
            "Your booking is confirmed. Present the handover OTP to the authorized SunnyBhai representative "
            "when collecting the vehicle. A fresh one-time handover code will be emailed to you at pickup."
        )
    elif event_type == "booking_handed_over":
        handover_at = str(payload.get("handover_completed_at") or "").strip()
        handover_notice = (
            f"Vehicle handed over successfully{f' at {handover_at}' if handover_at else ''}."
        )

    plain_lines = [
        f"Catrent — {event_titles.get(event_type, 'Booking update')}",
        f"Hello {customer},",
        instructions,
    ]
    if handover_notice and handover_notice not in instructions:
        plain_lines.append(handover_notice)
    plain_lines.extend([
        f"Booking reference: {reference}",
        f"Car: {car}",
        f"Pickup: {pickup}" + (f" ({location})" if location else ""),
        f"Return: {returns}",
        f"Status: {status}",
        f"Payment status (manually maintained): {payment_status}",
    ])
    if rental_amount:
        plain_lines.append(f"Rental amount: ₹{rental_amount}")
    if security_deposit:
        plain_lines.append(
            f"Security deposit: ₹{security_deposit} (Refundable after returning the car to the owner.)"
        )
    if total:
        total_label = "Total payable" if (rental_amount or security_deposit) else "Estimated total"
        plain_lines.append(f"{total_label}: ₹{total}")
    if remarks:
        plain_lines.append(f"Update from Catrent: {remarks}")
    if tracking_url:
        plain_lines.append(f"Track booking: {tracking_url}")
    if support_phone:
        plain_lines.append(f"Support: {support_phone}")
    if support_email:
        plain_lines.append(f"Email: {support_email}")
    plain = "\n".join(plain_lines)

    safe = lambda value: escape(value, quote=True)
    rows = [
        ("Booking reference", reference),
        ("Car", car),
        ("Pickup", pickup + (f" · {location}" if location else "")),
        ("Return", returns),
        ("Booking status", status),
        ("Payment status", payment_status),
    ]
    if rental_amount:
        rows.append(("Rental amount", f"₹{rental_amount}"))
    if security_deposit:
        rows.append(
            ("Security deposit", f"₹{security_deposit} — Refundable after returning the car to the owner.")
        )
    if total:
        total_label = "Total payable" if (rental_amount or security_deposit) else "Estimated total"
        rows.append((total_label, f"₹{total}"))
    table_rows = "".join(
        f'<tr><th style="padding:10px;text-align:left;color:#667085;border-bottom:1px solid #e6e8eb">{safe(label)}</th>'
        f'<td style="padding:10px;text-align:right;color:#15191e;border-bottom:1px solid #e6e8eb">{safe(value)}</td></tr>'
        for label, value in rows
    )
    remarks_html = f'<p style="padding:12px;background:#f4f5f2;border-radius:6px">{safe(remarks)}</p>' if remarks else ""
    handover_html = (
        f'<p style="padding:12px;background:#f4f5f2;border-left:3px solid #15191e">{safe(handover_notice)}</p>'
        if handover_notice and handover_notice not in instructions else ""
    )
    button = (
        f'<a href="{safe(tracking_url)}" style="display:inline-block;padding:13px 20px;background:#d72638;color:#fff;'
        'text-decoration:none;font-weight:bold;border-radius:4px">Track booking</a>'
        if tracking_url else ""
    )
    support = " · ".join(safe(value) for value in (support_phone, support_email) if value)
    html = f'''<!doctype html><html lang="en"><body style="margin:0;background:#f4f5f2;font-family:Arial,sans-serif;color:#15191e">
      <div style="max-width:620px;margin:24px auto;background:#fff;border:1px solid #e6e8eb">
        <div style="padding:22px 28px;background:#111315;color:#fff;font-size:20px;font-weight:bold">CATRENT</div>
        <div style="padding:28px"><p style="color:#d72638;font-size:12px;font-weight:bold;letter-spacing:1px">{safe(event_titles.get(event_type, 'Booking update').upper())}</p>
          <h1 style="font-size:24px;margin:6px 0 12px">Hello {safe(customer)},</h1><p>{safe(instructions)}</p>
          <table role="presentation" style="width:100%;border-collapse:collapse;margin:20px 0">{table_rows}</table>
          {handover_html}{remarks_html}<p style="margin:24px 0">{button}</p>
          <p style="font-size:12px;color:#667085">For help, contact us{(': ' + support) if support else '.'}</p>
        </div><div style="padding:14px 28px;background:#f8f8f7;color:#667085;font-size:11px">Catrent · Self-drive rentals, on your terms.</div>
      </div></body></html>'''
    return subject, plain, html


def _resend_otp_content(booking_reference: str, code: str, expiry_minutes: int) -> tuple[str, str, str]:
    plain = (
        "CATRENT\n\n"
        f"Your booking tracking verification code is {code}.\n"
        f"It expires in {expiry_minutes} minutes.\n\n"
        "Never share this code with anyone, including Catrent staff."
    )
    safe_code = escape(code)
    safe_reference = escape(booking_reference)
    html = f'''<!doctype html><html lang="en"><body style="font-family:Arial,sans-serif;color:#15191e">
      <div style="max-width:560px;margin:24px auto;border:1px solid #e6e8eb">
        <header style="padding:20px;background:#111315;color:#fff;font-weight:bold">CATRENT</header>
        <main style="padding:24px"><h1 style="font-size:22px">Booking tracking verification</h1>
          <p>Use this code to view booking <strong>{safe_reference}</strong>:</p>
          <p style="font-size:30px;font-weight:bold;letter-spacing:6px">{safe_code}</p>
          <p>This code expires in {expiry_minutes} minutes.</p>
          <p style="color:#a12626">Never share this code with anyone, including Catrent staff.</p>
          <p>If you did not request this code, you can ignore this email.</p>
        </main></div></body></html>'''
    return "Catrent booking verification code", plain, html


def _resend_error(status: int, response_body: bytes) -> DeliveryError:
    try:
        details = json.loads(response_body.decode("utf-8"))
        error_name = str(details.get("name", "")).lower() if isinstance(details, dict) else ""
        detail_text = " ".join(
            str(details.get(key, "")) for key in ("name", "message", "type")
        ).lower() if isinstance(details, dict) else ""
    except (ValueError, UnicodeDecodeError):
        error_name = ""
        detail_text = ""
    if status == 401:
        return DeliveryError("Resend authentication failed; check RESEND_API_KEY.")
    sender_problem = any(word in detail_text for word in ("sender", "domain", "verified", "from address"))
    if status in {403, 422} and sender_problem:
        return DeliveryError("Resend rejected the sender address; verify the sender domain and address in Resend.")
    if status == 403:
        return DeliveryError("Resend rejected the request (HTTP 403); check API key permissions and sender configuration.")
    if status == 429:
        return DeliveryError("Resend rate limit was reached (HTTP 429).", retryable=True)
    if status == 409 and error_name == "concurrent_idempotent_requests":
        return DeliveryError("Resend is still processing this idempotent request.", retryable=True)
    if status >= 500:
        return DeliveryError(f"Resend returned a server error (HTTP {status}); acceptance is uncertain.", unknown=True)
    if status == 422:
        return DeliveryError("Resend rejected the email payload (HTTP 422).")
    return DeliveryError(f"Resend rejected the email request (HTTP {status}).")


def _send_resend_payload(
    settings: Settings,
    recipient: str,
    subject: str,
    plain: str,
    html: str,
    idempotency_key: str,
) -> DeliveryReceipt:
    if settings.email_provider.lower() != "resend":
        raise DeliveryError("Configured email provider is not supported.")
    api_key = settings.resend_api_key.strip()
    sender = settings.resend_from_email.strip()
    if not api_key or not sender:
        raise DeliveryError("Resend API key or sender address is not configured.")
    if not idempotency_key or len(idempotency_key) > 256:
        raise DeliveryError("Email idempotency key is invalid.")

    body = json.dumps({
        "from": sender,
        "to": [recipient],
        "subject": subject,
        "text": plain,
        "html": html,
    }).encode("utf-8")
    connection = http.client.HTTPSConnection(
        "api.resend.com",
        timeout=settings.resend_connect_timeout_seconds,
    )
    try:
        connection.request("POST", "/emails", body=body, headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
            "Idempotency-Key": idempotency_key,
        })
        if connection.sock is not None:
            connection.sock.settimeout(settings.resend_response_timeout_seconds)
        response = connection.getresponse()
        response_body = response.read(64 * 1024)
    except (OSError, TimeoutError, http.client.HTTPException):
        # The request may have reached Resend; preserve the unknown outcome.
        raise DeliveryError("Resend delivery outcome could not be confirmed.", unknown=True) from None
    finally:
        connection.close()

    if response.status < 200 or response.status >= 300:
        raise _resend_error(response.status, response_body)
    try:
        provider_response = json.loads(response_body.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise DeliveryError("Resend returned an unreadable response; delivery outcome is unknown.", unknown=True) from None
    if not isinstance(provider_response, dict) or not isinstance(provider_response.get("id"), str) or not provider_response["id"]:
        raise DeliveryError("Resend returned an invalid response; delivery outcome is unknown.", unknown=True)
    return DeliveryReceipt(provider_response["id"][:120])


def send_resend_email(
    settings: Settings,
    recipient: str,
    payload: dict[str, object],
    *,
    idempotency_key: str,
) -> DeliveryReceipt:
    subject, plain, html = render_booking_email(payload)
    return _send_resend_payload(settings, recipient, subject, plain, html, idempotency_key)


def _resend_handover_otp_content(
    booking_reference: str,
    car_name: str,
    code: str,
    expiry_minutes: int,
) -> tuple[str, str, str]:
    plain = (
        "SUNNYBHAI / CATRENT\n\n"
        f"Your vehicle handover OTP for booking {booking_reference} ({car_name}) is {code}.\n"
        f"This code expires in {expiry_minutes} minutes.\n\n"
        "Provide this code only to the authorized SunnyBhai representative at vehicle pickup. "
        "Never share it remotely or with anyone else."
    )
    safe_code = escape(code)
    safe_reference = escape(booking_reference)
    safe_car = escape(car_name)
    html = f'''<!doctype html><html lang="en"><body style="font-family:Arial,sans-serif;color:#15191e">
      <div style="max-width:560px;margin:24px auto;border:1px solid #e6e8eb">
        <header style="padding:20px;background:#111315;color:#fff;font-weight:bold">SUNNYBHAI · VEHICLE HANDOVER</header>
        <main style="padding:24px"><h1 style="font-size:22px">Vehicle pickup handover OTP</h1>
          <p>Share this one-time code with the authorized SunnyBhai representative when collecting <strong>{safe_car}</strong> (booking <strong>{safe_reference}</strong>):</p>
          <p style="font-size:30px;font-weight:bold;letter-spacing:6px">{safe_code}</p>
          <p>This code expires in {expiry_minutes} minutes and can only be used once.</p>
          <p style="color:#a12626">Never share this code before pickup or with anyone other than the authorized SunnyBhai representative.</p>
        </main></div></body></html>'''
    return f"SunnyBhai vehicle handover OTP · {booking_reference}", plain, html


def send_resend_handover_otp(
    settings: Settings,
    recipient: str,
    booking_reference: str,
    car_name: str,
    code: str,
    expiry_minutes: int = 10,
    *,
    idempotency_key: str,
) -> DeliveryReceipt:
    """Send a pickup handover OTP directly; the plaintext code is never persisted."""
    subject, plain, html = _resend_handover_otp_content(booking_reference, car_name, code, expiry_minutes)
    return _send_resend_payload(settings, recipient, subject, plain, html, idempotency_key)


def send_resend_otp(
    settings: Settings,
    recipient: str,
    booking_reference: str,
    code: str,
    expiry_minutes: int = 5,
    *,
    idempotency_key: str,
) -> DeliveryReceipt:
    """Send an OTP directly; the plaintext code is never added to the outbox."""
    subject, plain, html = _resend_otp_content(booking_reference, code, expiry_minutes)
    return _send_resend_payload(settings, recipient, subject, plain, html, idempotency_key)
