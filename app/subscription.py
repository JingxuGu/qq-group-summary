from __future__ import annotations

import html
from urllib.parse import quote


CONSENT_VERSION = "2026-09-08"
CONSENT_TEXT = (
    "I explicitly consent to receive one recurring QQ group summary email per day "
    "at the address above. I can unsubscribe at any time."
)


def build_unsubscribe_url(public_base_url: str, token: str) -> str:
    return (
        f"{public_base_url.rstrip('/')}/api/v1/subscription/unsubscribe"
        f"?token={quote(token, safe='')}"
    )


def add_unsubscribe_footer(text: str, html_body: str, unsubscribe_url: str) -> tuple[str, str]:
    safe_url = html.escape(unsubscribe_url, quote=True)
    text_footer = (
        "You are receiving this email because you explicitly subscribed to daily "
        f"QQ group summaries. Unsubscribe: {unsubscribe_url}"
    )
    html_footer = (
        '<hr style="margin:32px 0 18px;border:0;border-top:1px solid #d7e0e5">'
        '<p style="color:#60717c;font-size:12px;line-height:1.6">'
        'You are receiving this email because you explicitly subscribed to daily '
        f'QQ group summaries. <a href="{safe_url}">Unsubscribe</a>.'
        '</p>'
    )
    return f"{text.rstrip()}\n\n{text_footer}", f"{html_body}{html_footer}"
