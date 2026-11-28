"""Playwright local UI facade over playwright-docker."""

HOST_ALIAS = "hostmachine"
HOST_GATEWAY_ADD_HOST = f"--add-host={HOST_ALIAS}:host-gateway"
BASE_URL_ENV = "PLAYWRIGHT_BASE_URL"
