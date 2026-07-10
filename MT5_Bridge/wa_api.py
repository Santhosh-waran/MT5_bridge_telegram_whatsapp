# -*- coding: utf-8 -*-
"""WhatsApp Cloud API helper - sends buttons, lists, and text messages."""
import requests
import logging

log = logging.getLogger(__name__)


class WhatsAppAPI:
    """Wrapper for Meta WhatsApp Cloud API."""

    def __init__(self, phone_number_id: str, access_token: str):
        self.phone_id = phone_number_id
        self.token = access_token
        self.url = f"https://graph.facebook.com/v25.0/{phone_number_id}/messages"
        self.headers = {
            "Authorization": f"Bearer {access_token}",
            "Content-Type": "application/json",
        }

    def _send(self, payload: dict) -> bool:
        try:
            r = requests.post(self.url, headers=self.headers, json=payload, timeout=10)
            if r.status_code not in (200, 201):
                log.error(f"WA API error {r.status_code}: {r.text}")
                return False
            return True
        except Exception as e:
            log.error(f"WA API request failed: {e}")
            return False

    def send_text(self, to: str, text: str) -> bool:
        """Send a plain text message."""
        return self._send({
            "messaging_product": "whatsapp",
            "to": to,
            "type": "text",
            "text": {"body": text},
        })

    def send_buttons(self, to: str, body: str, buttons: list[dict]) -> bool:
        """
        Send a button message (max 3 buttons).
        buttons = [{"id": "trade", "title": "Trade"}, ...]
        """
        btn_list = []
        for b in buttons[:3]:
            btn_list.append({
                "type": "reply",
                "reply": {"id": b["id"], "title": b["title"][:20]}
            })
        return self._send({
            "messaging_product": "whatsapp",
            "to": to,
            "type": "interactive",
            "interactive": {
                "type": "button",
                "body": {"text": body},
                "action": {"buttons": btn_list},
            },
        })

    def send_list(self, to: str, body: str, button_text: str,
                  sections: list[dict]) -> bool:
        """
        Send a list message (up to 10 rows per section).
        sections = [{"title": "Menu", "rows": [{"id":"x","title":"X","description":"..."}]}]
        """
        return self._send({
            "messaging_product": "whatsapp",
            "to": to,
            "type": "interactive",
            "interactive": {
                "type": "list",
                "body": {"text": body},
                "action": {
                    "button": button_text[:20],
                    "sections": sections,
                },
            },
        })

    def mark_read(self, message_id: str) -> bool:
        """Mark a message as read (blue ticks)."""
        return self._send({
            "messaging_product": "whatsapp",
            "status": "read",
            "message_id": message_id,
        })
