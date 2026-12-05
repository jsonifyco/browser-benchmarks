import time
import urllib.parse
from typing import Any

import requests
from playwright.sync_api import sync_playwright

from .core import Adapter, RunContext, capture_cdp_or_playwright_screenshot


class AnchorAdapter(Adapter):
    def __init__(self, source: str, source_config: dict[str, Any]) -> None:
        super().__init__(source, source_config)
        self.api_key = self.config.get("api_key")
        if not self.api_key:
            raise RuntimeError("Anchor api_key not found in config")

    @property
    def headers(self) -> dict[str, str]:
        return {"anchor-api-key": self.api_key, "Content-Type": "application/json"}

    @property
    def request_timeout(self) -> float:
        return (self.config["page_timeout_ms"] + self.config["wait_after_load_ms"]) / 1000 + 30

    def build_session_payload(self) -> dict[str, Any]:
        session: dict[str, Any] = {
            "recording": {"active": False},
            "timeout": {
                "max_duration": int(self.config["max_duration_minutes"]),
                "idle_timeout": int(self.config["idle_timeout_minutes"]),
            },
            "proxy": {"active": True, "country_code": self.config["proxy_country"]},
        }
        if self.config["proxy_type"]:
            session["proxy"]["type"] = self.config["proxy_type"]
        if self.config["hardware"]:
            session["hardware"] = self.config["hardware"]

        browser: dict[str, Any] = {
            "captcha_solver": {"active": bool(self.config["captcha_solver"])},
        }
        if self.config["extra_stealth"]:
            browser["extra_stealth"] = {"active": True}
        if not self.config["hardware"]:
            browser["headless"] = {"active": bool(self.config["headless"])}
            browser["adblock"] = {"active": bool(self.config["adblock"])}
            browser["popup_blocker"] = {"active": bool(self.config["popup_blocker"])}
            browser["viewport"] = {
                "width": self.config["viewport_width"],
                "height": self.config["viewport_height"],
            }
        return {"session": session, "browser": browser}

    def create_session(self) -> dict[str, Any]:
        response = None
        for attempt in range(1, self.config["api_retry_attempts"] + 1):
            response = requests.post(
                f"{self.config['api_url']}/v1/sessions",
                headers=self.headers,
                json=self.build_session_payload(),
                timeout=self.request_timeout,
            )
            if response.status_code != 429 or attempt == self.config["api_retry_attempts"]:
                break
            retry_after = response.headers.get("Retry-After", "")
            time.sleep(min(float(retry_after), 65.0) if retry_after.isdigit() else 15.0)
        if response.status_code >= 400:
            raise RuntimeError(f"Anchor create HTTP {response.status_code}: {response.text[:500]}")
        data = response.json().get("data") or {}
        if not data.get("id") or not data.get("cdp_url"):
            raise RuntimeError("Anchor create response is missing id or cdp_url")
        return data

    def end_session(self, session_id: str) -> None:
        try:
            requests.delete(
                f"{self.config['api_url']}/v1/sessions/{urllib.parse.quote(session_id, safe='')}",
                headers=self.headers,
                timeout=30,
            )
        except Exception:
            pass

    def capture(self, ctx: RunContext, url: str, index: int, attempt: int) -> dict[str, Any]:
        started = time.time()
        path = self.screenshot_path(ctx, url, index)
        path.parent.mkdir(parents=True, exist_ok=True)

        session = self.create_session()
        session_id = str(session["id"])
        try:
            with sync_playwright() as p:
                browser = p.chromium.connect_over_cdp(session["cdp_url"])
                try:
                    context = browser.contexts[0] if browser.contexts else browser.new_context()
                    page = context.pages[0] if context.pages else context.new_page()
                    try:
                        page.goto(url, wait_until="load", timeout=self.config["page_timeout_ms"])
                    except Exception:
                        page.goto(url, wait_until="domcontentloaded", timeout=self.config["page_timeout_ms"])
                    page.wait_for_timeout(self.config["wait_after_load_ms"])
                    screenshot_bytes = capture_cdp_or_playwright_screenshot(page, context)
                    if not screenshot_bytes:
                        raise RuntimeError("empty screenshot")
                    path.write_bytes(screenshot_bytes)
                finally:
                    browser.close()
        finally:
            self.end_session(session_id)

        return {
            "local_path": str(path.resolve()),
            "session_id": session_id,
            "seconds": round(time.time() - started, 2),
        }
