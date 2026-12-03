import re, sys
from playwright.sync_api import sync_playwright
B = "http://localhost:5055"
errs = []
def watch(page, tag):
    page.on("console", lambda m: errs.append((tag, m.type, m.text)) if m.type in ("error",) else None)
    page.on("pageerror", lambda e: errs.append((tag, "pageerror", str(e))))
with sync_playwright() as p:
    br = p.chromium.launch()
    ctx = br.new_context(viewport={"width": 1280, "height": 800}, accept_downloads=True)
    pg = ctx.new_page(); watch(pg, "admin")
    pg.goto(B + "/#/dashboard"); pg.wait_for_selector(".login")
    assert pg.locator(".side").count() == 0, "dashboard visible without login"
    pg.screenshot(path="/tmp/e2e-shots/01-login.png")
    pg.fill("input[autocomplete=username]", "owner"); pg.fill("input[type=password]", "wrong"); pg.click("button[type=submit]")
    pg.wait_for_selector("p.err:not(:empty)"); print("wrong pw msg:", pg.inner_text("p.err"))
    pg.fill("input[type=password]", "Strong#Pass1"); pg.click("button[type=submit]")
    pg.wait_for_selector(".side"); pg.wait_for_selector(".stats")
    print("menu:", pg.locator(".side a.nav").all_inner_texts())
    # prices via settings UI
    pg.click("text=Settings"); pg.click("button[role=tab]:has-text('Fuels & prices')"); pg.wait_for_selector(".ed")
    for i, price in enumerate(["102.50", "110.00", "93.17", "108.40"]):
        pg.locator(".ed").nth(i).locator("input[type=text]").nth(1).fill(price)
    pg.click("text=Save fuels"); pg.wait_for_selector(".toast.good"); print("fuels saved")
    # bill via UI
    pg.click("a.nav:has-text('New Invoice')"); pg.wait_for_selector(".fuelrow")
    print("next no:", pg.inner_text(".card .muted.small"))
    pg.locator("input[list=dl-cust]").fill("Ravi Transport"); pg.locator("input[list=dl-veh]").fill("tn 38 ab 1234")
    pg.locator(".fuelrow select").select_option(label="Diesel")
    pg.locator(".fuelrow input").nth(1).fill("10.5")
    print("live line amount:", pg.inner_text(".fuelrow .amt"), "| total:", pg.inner_text(".totalbar strong"))
    pg.click("text=+ Add fuel line"); pg.locator(".fuelrow").nth(1).locator("select").select_option(label="Petrol")
    pg.locator(".fuelrow").nth(1).locator("input").nth(1).fill("5")
    print("total after 2nd line:", pg.inner_text(".totalbar strong"))
    pg.screenshot(path="/tmp/e2e-shots/02-form.png", full_page=True)
    pg.click("label:has-text('Credit')"); pg.click("button:has-text('Save'):not(:has-text('Print'))")
    pg.wait_for_selector(".pdfwrap"); print("bill page:", pg.inner_text("h1")); pg.wait_for_timeout(800)
    pg.screenshot(path="/tmp/e2e-shots/03-bill.png")
    pdf_blob = pg.evaluate("fetch(location.origin+'/api/invoices/1/pdf').then(r=>r.status)"); print("pdf status", pdf_blob)
    # history + search
    pg.click("a.nav:has-text('Invoices')"); pg.wait_for_selector("tbody tr")
    pg.fill("input[type=search]", "ravi"); pg.wait_for_timeout(700); print("history rows after search:", pg.locator("tbody tr").count())
    pg.fill("input[type=search]", "zzz"); pg.wait_for_timeout(700); print("no match:", pg.locator(".empty").first.inner_text())
    pg.fill("input[type=search]", "")
    pg.wait_for_timeout(700)
    with pg.expect_download() as d: pg.click("button:has-text('Export Excel')")
    print("download:", d.value.suggested_filename)
    with pg.expect_download() as d: pg.click("button:has-text('Export PDF')")
    print("download:", d.value.suggested_filename)
    # credit & payment
    pg.click("a.nav:has-text('Cash & Credit')"); pg.wait_for_selector("tbody tr"); pg.click("tbody tr")
    pg.wait_for_selector(".modal"); print("statement:", pg.inner_text(".modal h2"))
    pg.fill(".modal input[inputmode=decimal]", "200"); pg.click(".modal button:has-text('Record payment')"); pg.wait_for_selector(".toast.good")
    pg.wait_for_timeout(600); pg.screenshot(path="/tmp/e2e-shots/04-credit.png")
    pg.keyboard.press("Escape")
    # reports
    pg.click("a.nav:has-text('Reports')"); pg.wait_for_selector("tfoot"); pg.screenshot(path="/tmp/e2e-shots/05-reports.png")
    # dashboard
    pg.click("a.nav:has-text('Dashboard')"); pg.wait_for_selector(".bars"); pg.screenshot(path="/tmp/e2e-shots/06-dashboard.png", full_page=True)
    # customisation: rename menu + hide a widget + theme
    pg.click("a.nav:has-text('Settings')"); pg.click("button[role=tab]:has-text('Menu')"); pg.wait_for_selector(".ed")
    pg.locator(".ed").nth(1).locator("input[type=text]").first.fill("Make Bill")
    pg.locator(".ed").nth(0).locator("button:has-text('↓')").click()
    pg.click("text=Save changes"); pg.wait_for_selector(".toast.good")
    pg.wait_for_timeout(800)
    print("menu after edit:", pg.locator(".side a.nav").all_inner_texts()[:3])
    pg.click("button[role=tab]:has-text('Appearance')"); pg.wait_for_selector("input[type=color]")
    pg.locator("input[type=color]").first.evaluate("e=>{e.value='#7a1f1f';e.dispatchEvent(new Event('input',{bubbles:true}))}")
    pg.click("text=Save changes"); pg.wait_for_selector(".toast.good")
    print("primary now:", pg.evaluate("getComputedStyle(document.documentElement).getPropertyValue('--primary')"))
    pg.click("button[role=tab]:has-text('Bill layout')"); pg.wait_for_selector(".ed")
    pg.click("text=Preview bill"); pg.wait_for_selector(".modal"); print("preview opened"); pg.keyboard.press("Escape")
    # users
    pg.click("a.nav:has-text('Users')"); pg.click("button:has-text('+ Add user')")
    pg.fill(".modal input >> nth=0", "ravi.staff"); pg.fill(".modal input[placeholder='Temporary password']", "Temp#Pass12345")
    pg.click(".modal button[type=submit]"); pg.wait_for_selector(".toast.good"); pg.wait_for_selector("text=ravi.staff")
    print("users:", pg.locator("tbody tr").count())
    # staff in a separate context
    c2 = br.new_context(viewport={"width": 390, "height": 800}, is_mobile=True, has_touch=True)
    s = c2.new_page(); watch(s, "staff"); s.goto(B)
    s.fill("input[autocomplete=username]", "ravi.staff"); s.fill("input[type=password]", "Temp#Pass12345"); s.click("button[type=submit]")
    s.wait_for_selector("text=Please set your own password")
    s.fill("input[autocomplete=current-password]", "Temp#Pass12345")
    s.locator("input[autocomplete=new-password]").nth(0).fill("Staff#Secret2026"); s.locator("input[autocomplete=new-password]").nth(1).fill("Staff#Secret2026")
    s.click("button[type=submit]"); s.wait_for_selector(".top")
    s.click(".top button"); s.wait_for_selector("body.nav-open"); s.screenshot(path="/tmp/e2e-shots/07-mobile-menu.png")
    print("staff menu:", s.locator(".side a.nav").all_inner_texts())
    s.goto(B + "/#/settings"); s.wait_for_timeout(700); print("staff on settings:", s.locator("#view").inner_text()[:80])
    s.goto(B + "/#/users"); s.wait_for_timeout(700); print("staff on users:", s.locator("#view").inner_text()[:80])
    s.goto(B + "/#/new"); s.wait_for_selector(".fuelrow"); s.screenshot(path="/tmp/e2e-shots/08-mobile-form.png", full_page=True)
    print("staff rate readonly:", s.locator(".fuelrow input").first.get_attribute("readonly") is not None)
    # real-time sync: admin creates bill, staff dashboard/history refresh
    s.goto(B + "/#/history"); s.wait_for_selector("tbody tr"); before = s.locator("tbody tr").count()
    pg.click("a.nav:has-text('Make Bill')"); pg.wait_for_selector(".fuelrow")
    pg.locator(".fuelrow input").nth(1).fill("2"); pg.click("button:has-text('Save'):not(:has-text('Print'))"); pg.wait_for_selector(".pdfwrap")
    for _ in range(30):
        if s.locator("tbody tr").count() > before: break
        s.wait_for_timeout(500)
    print("sync: staff list updated automatically:", s.locator("tbody tr").count() > before)
    # logout + persistence
    pg.click("text=Sign out"); pg.wait_for_selector(".login"); pg.goto(B + "/#/history"); pg.wait_for_selector(".login")
    print("after sign-out history requires login:", pg.locator(".login").count() == 1)
    pg.fill("input[autocomplete=username]", "owner"); pg.fill("input[type=password]", "Strong#Pass1"); pg.click("button[type=submit]")
    pg.wait_for_selector(".side"); pg.goto(B + "/#/history"); pg.wait_for_selector("tbody tr"); print("bills after re-login:", pg.locator("tbody tr").count())
    # forgot password page
    pg.click("text=Sign out"); pg.wait_for_selector(".login"); pg.click("text=Forgot password?"); pg.wait_for_selector("text=Request reset"); pg.fill("input", "ravi.staff"); pg.click("button[type=submit]"); pg.wait_for_selector("p[role=status]:not(:empty)")
    print("forgot:", pg.inner_text("p[role=status]"))
    br.close()
print("CONSOLE/PAGE ERRORS:", errs)
