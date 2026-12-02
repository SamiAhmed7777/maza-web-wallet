#!/usr/bin/env python3
"""Browser check: does the real wallet UI come up with MAZA wired in?

Uses the local Chromium through Playwright, drives the actual page, records
console errors, asserts the coin is operational in the running app, and
captures a screenshot for visual inspection.

Usage: python3 tools/ui_check.py [url] [screenshot.png]
"""

import json
import sys

from playwright.sync_api import sync_playwright

URL = sys.argv[1] if len(sys.argv) > 1 else "https://127.0.0.1:8443/index.html"
SHOT = sys.argv[2] if len(sys.argv) > 2 else "/root/.hermes/cache/scratch/maza-ui.png"

PROBE = """(() => {
  const out = {errors: []};
  try {
    out.hasMaza = typeof supportedCoins !== 'undefined' && !!supportedCoins.maza;
    out.stateServiceKeys = out.hasMaza ? Object.keys(supportedCoins.maza.stateService || {}).length : 0;
    out.targets = typeof walletCoinTargets !== 'undefined' ? Array.from(walletCoinTargets) : null;
    out.operational = typeof operationalWalletCoins === 'function' ? operationalWalletCoins() : null;
    const combo = document.getElementById('comboSupported');
    out.comboValues = combo ? Array.from(combo.options).map(o => o.value) : null;
    const phrase = supportedCoins.maza.stateService.testMnemonic;
    out.derived = [0, 1, 10].map(i => deriveCoinAddress(phrase, i, 'maza'));
    out.specAddresses = [0, 1, 10].map(i => supportedCoins.maza.stateService.testAddresses[i]);
    out.derivedMatchesSpec = out.derived.every((a, n) => a === out.specAddresses[n]);
    out.balanceText = (document.getElementById('idBalance') || {}).textContent || null;
    out.visibleModal = !!document.querySelector('.modal.show');
    out.bodyText = (document.body.innerText || '').slice(0, 400);
  } catch (e) { out.errors.push(String(e)); }
  return out;
})()"""


def main():
    console = []
    page_errors = []
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            executable_path="/usr/bin/google-chrome",
            args=["--no-sandbox", "--disable-dev-shm-usage"])
        context = browser.new_context(viewport={"width": 1200, "height": 900}, ignore_https_errors=True)
        page = context.new_page()
        page.on("console", lambda message: console.append("%s: %s" % (message.type, message.text)))
        page.on("pageerror", lambda error: page_errors.append(str(error)))
        page.goto(URL, wait_until="load", timeout=30000)
        page.wait_for_timeout(4500)
        result = page.evaluate(PROBE)
        page.screenshot(path=SHOT, full_page=False)
        browser.close()

    print(json.dumps({
        "result": result,
        "pageErrors": page_errors,
        "consoleTail": console[-25:],
        "screenshot": SHOT,
    }, indent=1))
    ok = (result.get("hasMaza") and result.get("derivedMatchesSpec")
          and "maza" in (result.get("operational") or []) and not page_errors)
    print("\nUI CHECK: " + ("PASS" if ok else "FAIL"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
