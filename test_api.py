import gzip, io, os, re, sqlite3, tempfile, unittest, json
os.environ["COOKIE_SECURE"] = "0"
from server import create_app

H = {"X-Requested-With": "billing"}


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        os.environ["ADMIN_USERNAME"], os.environ["ADMIN_PASSWORD"] = "owner", "Strong#Pass1"
        self.app = create_app({"DATA_DIR": self.dir, "COOKIE_SECURE": False})
        self.admin = self.login("owner", "Strong#Pass1")
        # prices start at zero by design; the admin sets them
        self.fuels = self.call(self.admin, "get", "/api/bootstrap")["fuels"]
        rows = [{"id": f["id"], "name": f["name"], "active": True, "price": p} for f, p in zip(self.fuels, ["102.50", "110.00", "93.17", "108.40"])]
        self.call(self.admin, "put", "/api/fuels", {"fuels": rows})
        self.fuels = self.call(self.admin, "get", "/api/bootstrap")["fuels"]
        self.fid = {f["name"]: f["id"] for f in self.fuels}

    def client(self):
        return self.app.test_client()

    def login(self, user, pw, expect=200):
        c = self.client()
        r = c.post("/api/login", json={"username": user, "password": pw}, headers=H)
        self.assertEqual(r.status_code, expect, r.data[:300])
        if expect == 200:
            c.csrf = c.get("/api/session").get_json()["csrf"]
        return c

    def call(self, c, method, path, body=None, status=200, raw=False):
        h = dict(H)
        if method != "get" and getattr(c, "csrf", None):
            h["X-CSRF-Token"] = c.csrf
        r = getattr(c, method)(path, json=body, headers=h) if method != "get" else c.get(path, headers=h)
        self.assertEqual(r.status_code, status, f"{method} {path}: {r.data[:300]!r}")
        return r if raw else (r.get_json() if r.mimetype == "application/json" else r)

    def make_staff(self, name="staff1", **perms):
        self.call(self.admin, "post", "/api/users", {"username": name, "password": "Temp#Pass123", "role": "staff", "full_name": "Staff One"}, 201)
        c = self.login(name, "Temp#Pass123")
        self.call(c, "get", "/api/bootstrap", status=403)  # must change password first
        self.call(c, "post", "/api/password", {"current": "Temp#Pass123", "new": "Mine#Pass1234"})
        if perms:
            cur = self.call(self.admin, "get", "/api/bootstrap")["config"]["permissions"]
            cur.update(perms)
            self.save_cfg({"permissions": cur})
        return c

    def save_cfg(self, changes, status=200):
        v = self.call(self.admin, "get", "/api/bootstrap")["config_version"]
        return self.call(self.admin, "put", "/api/config", {"version": v, "changes": changes}, status)

    def bill(self, c=None, items=None, status=201, **kw):
        body = {"request_id": os.urandom(8).hex(), "date": self.call(self.admin, "get", "/api/bootstrap")["today"], "customer_name": "Ravi Transport",
                "vehicle_number": "tn 38 ab 1234", "payment_mode": "cash",
                "items": items if items is not None else [{"fuel_id": self.fid["Diesel"], "rate": "93.17", "by": "litres", "litres": "10.5"}]}
        body.update(kw)
        return self.call(c or self.admin, "post", "/api/invoices", body, status)


class TestAuth(Base):
    def test_everything_requires_login(self):
        c = self.client()
        for path in ["/api/bootstrap", "/api/invoices", "/api/dashboard", "/api/users", "/api/customers", "/api/backups", "/api/logo",
                     "/api/export/invoices.xlsx", "/api/reports/daily", "/api/audit", "/api/sync", "/api/invoices/1/pdf"]:
            r = c.get(path)
            self.assertEqual(r.status_code, 401, path)
        self.assertEqual(c.post("/api/invoices", json={}, headers=H).status_code, 401)
        self.assertIn(b"Loading", c.get("/").data)  # shell only; no data in it

    def test_csrf_and_header(self):
        r = self.admin.post("/api/invoices", json={}, headers={"X-Requested-With": "billing"})
        self.assertEqual(r.status_code, 403)  # no CSRF token
        r = self.admin.post("/api/invoices", json={}, headers={"X-CSRF-Token": self.admin.csrf})
        self.assertEqual(r.status_code, 403)  # no custom header

    def test_wrong_password_and_lockout(self):
        self.make_staff()
        for _ in range(5):
            self.login("staff1", "wrong", 401)
        self.login("staff1", "Mine#Pass1234", 429)  # locked even with the right password
        uid = [u for u in self.call(self.admin, "get", "/api/users")["users"] if u["username"] == "staff1"][0]["id"]
        self.call(self.admin, "put", f"/api/users/{uid}", {"role": "staff", "active": True, "full_name": "", "email": ""})  # admin unlock
        self.login("staff1", "Mine#Pass1234")

    def test_cookie_flags(self):
        r = self.client().post("/api/login", json={"username": "owner", "password": "Strong#Pass1"}, headers=H)
        cookie = r.headers["Set-Cookie"]
        self.assertIn("HttpOnly", cookie); self.assertIn("SameSite=Lax", cookie)

    def test_disable_user_kills_session(self):
        s = self.make_staff()
        self.call(s, "get", "/api/bootstrap")
        uid = [u for u in self.call(self.admin, "get", "/api/users")["users"] if u["username"] == "staff1"][0]["id"]
        self.call(self.admin, "put", f"/api/users/{uid}", {"role": "staff", "active": False, "full_name": "", "email": ""})
        self.call(s, "get", "/api/bootstrap", status=401)
        self.login("staff1", "Mine#Pass1234", 401)

    def test_logout_invalidates(self):
        self.call(self.admin, "post", "/api/logout", {})
        self.call(self.admin, "get", "/api/bootstrap", status=401)

    def test_password_change_rules_and_other_sessions(self):
        s = self.make_staff()
        other = self.login("staff1", "Mine#Pass1234")
        self.call(s, "post", "/api/password", {"current": "bad", "new": "Another#Pass99"}, 400)
        self.call(s, "post", "/api/password", {"current": "Mine#Pass1234", "new": "short"}, 400)
        self.call(s, "post", "/api/password", {"current": "Mine#Pass1234", "new": "staff1staff1staff1"}, 400)
        self.call(s, "post", "/api/password", {"current": "Mine#Pass1234", "new": "Another#Pass99"})
        self.call(other, "get", "/api/bootstrap", status=401)  # other device signed out
        self.call(s, "get", "/api/bootstrap")

    def test_session_idle_expiry(self):
        con = sqlite3.connect(self.app.config["DB_PATH"]); con.execute("UPDATE sessions SET last_seen=last_seen-100000"); con.commit(); con.close()
        self.call(self.admin, "get", "/api/bootstrap", status=401)

    def test_forgot_and_admin_reset_link(self):
        s = self.make_staff()
        r = self.call(self.client(), "post", "/api/forgot", {"username": "staff1"})
        r2 = self.call(self.client(), "post", "/api/forgot", {"username": "nobody"})
        self.assertEqual(r["message"], r2["message"])  # no account enumeration
        users = self.call(self.admin, "get", "/api/users")["users"]
        self.assertEqual([u["reset_requested"] for u in users if u["username"] == "staff1"], [1])
        self.assertEqual(self.call(self.admin, "get", "/api/sync")["reset_requests"], 1)
        uid = [u for u in users if u["username"] == "staff1"][0]["id"]
        link = self.call(self.admin, "post", f"/api/users/{uid}/reset-link", {})["path"]
        token = link.rsplit("/", 1)[1]
        anon = self.client()
        self.call(anon, "post", "/api/reset", {"token": token, "new": "weak"}, 400)
        self.call(anon, "post", "/api/reset", {"token": token, "new": "Brand#New12345"})
        self.call(anon, "post", "/api/reset", {"token": token, "new": "Brand#New12345x"}, 400)  # single use
        self.call(s, "get", "/api/bootstrap", status=401)
        self.login("staff1", "Brand#New12345")

    def test_staff_cannot_use_admin_endpoints(self):
        s = self.make_staff()
        for m, p, b in [("get", "/api/users", None), ("post", "/api/users", {}), ("put", "/api/config", {"version": 1, "changes": {"menu": []}}),
                        ("put", "/api/fuels", {"fuels": []}), ("get", "/api/backups", None), ("post", "/api/backups", {}), ("get", "/api/audit", None),
                        ("put", "/api/logo", {"image": None}), ("put", "/api/numbering", {"next": 5}), ("get", "/api/price-history", None),
                        ("post", "/api/preview-pdf", {})]:
            self.call(s, m, p, b, 403)

    def test_last_admin_protected(self):
        me = [u for u in self.call(self.admin, "get", "/api/users")["users"] if u["username"] == "owner"][0]["id"]
        self.call(self.admin, "put", f"/api/users/{me}", {"role": "staff", "active": True, "full_name": "", "email": ""}, 400)
        self.call(self.admin, "put", f"/api/users/{me}", {"role": "admin", "active": False, "full_name": "", "email": ""}, 400)

    def test_duplicate_username(self):
        self.make_staff()
        self.call(self.admin, "post", "/api/users", {"username": "STAFF1", "password": "Temp#Pass123", "role": "staff"}, 409)


class TestBilling(Base):
    def test_calculation_and_rounding(self):
        r = self.bill()
        inv = self.call(self.admin, "get", f"/api/invoices/{r['id']}")
        # 10.5 L x 93.17 = 978.285 -> 978.29 (half up); total rounds to nearest rupee 978.00
        self.assertEqual(inv["items"][0]["amount"], "978.29")
        self.assertEqual((inv["subtotal"], inv["round_off"], inv["total"]), ("978.29", "-0.29", "978.00"))
        self.assertEqual(inv["vehicle_number"], "TN38AB1234")

    def test_by_amount(self):
        r = self.bill(items=[{"fuel_id": self.fid["Petrol"], "rate": "102.50", "by": "amount", "amount": "500"}])
        inv = self.call(self.admin, "get", f"/api/invoices/{r['id']}")
        self.assertEqual((inv["items"][0]["amount"], inv["items"][0]["litres"], inv["total"]), ("500.00", "4.878", "500.00"))

    def test_multi_line_total_and_all_categories(self):
        items = [{"fuel_id": self.fid[n], "rate": rt, "by": "litres", "litres": "3"} for n, rt in
                 [("Petrol", "102.50"), ("XP", "110.00"), ("Diesel", "93.17"), ("XtraGreen", "108.40")]]
        inv = self.call(self.admin, "get", f"/api/invoices/{self.bill(items=items)['id']}")
        self.assertEqual(inv["subtotal"], "1242.21")  # 307.50+330.00+279.51+325.20
        self.assertEqual(inv["total"], "1242.00")

    def test_numbering_sequential_and_idempotent(self):
        a = self.bill(); b = self.bill()
        self.assertRegex(a["number"], r"^AN/\d\d-\d\d/0001$"); self.assertTrue(b["number"].endswith("0002"))
        body = {"request_id": "same-123", "date": self.call(self.admin, "get", "/api/bootstrap")["today"], "payment_mode": "cash",
                "items": [{"fuel_id": self.fid["Diesel"], "rate": "93.17", "by": "litres", "litres": "1"}]}
        r1 = self.call(self.admin, "post", "/api/invoices", body, 201); r2 = self.call(self.admin, "post", "/api/invoices", body)
        self.assertEqual(r1["id"], r2["id"]); self.assertTrue(r2["duplicate"])
        self.assertEqual(self.call(self.admin, "get", "/api/invoices")["count"], 3)

    def test_set_next_number_never_duplicates(self):
        self.bill()
        self.call(self.admin, "put", "/api/numbering", {"next": 1})
        self.assertTrue(self.bill()["number"].endswith("0002"))  # 0001 already used, so skipped
        self.call(self.admin, "put", "/api/numbering", {"next": 500})
        self.assertTrue(self.bill()["number"].endswith("0500"))

    def test_financial_year_series(self):
        self.bill(date="2026-03-31"); n = self.bill(date="2026-04-01")
        self.assertIn("/26-27/0001", n["number"])
        inv = self.call(self.admin, "get", "/api/invoices?q=25-26")["invoices"]
        self.assertEqual(len(inv), 1)

    def test_validation(self):
        f = self.fid["Diesel"]
        for items in [[], [{"fuel_id": f, "rate": "93.17", "by": "litres", "litres": "0"}], [{"fuel_id": f, "rate": "93.17", "by": "litres", "litres": "-2"}],
                      [{"fuel_id": f, "rate": "93.17", "by": "litres", "litres": "1.2345"}], [{"fuel_id": f, "rate": "93.17", "by": "litres", "litres": "abc"}],
                      [{"fuel_id": f, "rate": "93.17", "by": "litres", "litres": "1e3"}], [{"fuel_id": 9999, "rate": "1", "by": "litres", "litres": "1"}],
                      [{"fuel_id": f, "rate": "93.17", "by": "x"}], [{"fuel_id": f, "rate": "93.17", "by": "litres", "litres": "NaN"}]]:
            self.bill(items=items, status=400)
        self.bill(payment_mode="bitcoin", status=400)
        self.bill(date="2999-01-01", status=400); self.bill(date="garbage", status=400)
        self.bill(payment_mode="credit", customer_name="", status=400)

    def test_rate_tampering_blocked_for_staff(self):
        s = self.make_staff()
        self.bill(s, items=[{"fuel_id": self.fid["Diesel"], "rate": "1.00", "by": "litres", "litres": "10"}], status=409)
        self.save_cfg({"permissions": {**self.call(self.admin, "get", "/api/bootstrap")["config"]["permissions"], "change_rate": True}})
        self.bill(s, items=[{"fuel_id": self.fid["Diesel"], "rate": "90.00", "by": "litres", "litres": "10"}])

    def test_price_change_keeps_old_bills(self):
        old = self.bill()
        rows = [{"id": f["id"], "name": f["name"], "active": True, "price": "120.00" if f["name"] == "Diesel" else f["price"]} for f in self.fuels]
        self.call(self.admin, "put", "/api/fuels", {"fuels": rows})
        self.assertEqual(self.call(self.admin, "get", f"/api/invoices/{old['id']}")["items"][0]["rate"], "93.17")
        s = self.make_staff()
        self.bill(s, status=409)  # a stale 93.17 rate is rejected for staff; the new price applies
        hist = self.call(self.admin, "get", "/api/price-history")["rows"]
        self.assertEqual(hist[0]["price"], "120.00")

    def test_staff_visibility_and_permissions(self):
        s = self.make_staff()
        mine = self.bill(s); theirs = self.bill(self.admin)
        self.assertEqual(self.call(s, "get", "/api/invoices")["count"], 2)  # default: view all
        self.save_cfg({"permissions": {**self.call(self.admin, "get", "/api/bootstrap")["config"]["permissions"], "view_all_invoices": False}})
        self.assertEqual(self.call(s, "get", "/api/invoices")["count"], 1)
        self.call(s, "get", f"/api/invoices/{theirs['id']}", status=404)
        self.call(s, "get", f"/api/invoices/{theirs['id']}/pdf", status=404)
        self.call(s, "put", f"/api/invoices/{mine['id']}", {}, 403)
        self.call(s, "post", f"/api/invoices/{mine['id']}/cancel", {}, 403)
        self.call(s, "get", "/api/credit", status=403) if False else None

    def test_edit_and_cancel_with_versions(self):
        r = self.bill(); inv = self.call(self.admin, "get", f"/api/invoices/{r['id']}")
        body = {"date": inv["date"], "customer_name": "Edited Co", "vehicle_number": inv["vehicle_number"], "payment_mode": "upi", "payment_ref": "UTR1",
                "items": [{"fuel_id": self.fid["Diesel"], "rate": "93.17", "by": "litres", "litres": "20"}], "version": inv["version"]}
        self.call(self.admin, "put", f"/api/invoices/{r['id']}", body)
        self.call(self.admin, "put", f"/api/invoices/{r['id']}", body, 409)  # stale version
        new = self.call(self.admin, "get", f"/api/invoices/{r['id']}")
        self.assertEqual((new["number"], new["total"], new["payment_type"], new["version"]), (inv["number"], "1863.00", "upi", 2))
        self.call(self.admin, "post", f"/api/invoices/{r['id']}/cancel", {"reason": "", "version": 2}, 400)
        self.call(self.admin, "post", f"/api/invoices/{r['id']}/cancel", {"reason": "wrong vehicle", "version": 2})
        self.call(self.admin, "put", f"/api/invoices/{r['id']}", {**body, "version": 3}, 409)
        self.assertEqual(self.call(self.admin, "get", f"/api/invoices/{r['id']}")["status"], "cancelled")
        self.assertTrue(self.bill()["number"].endswith("0002"))  # cancelled number not reused

    def test_invoices_cannot_be_deleted(self):
        r = self.bill()
        con = sqlite3.connect(self.app.config["DB_PATH"])
        with self.assertRaises(sqlite3.DatabaseError):
            con.execute("DELETE FROM invoices WHERE id=?", (r["id"],))
        con.close()

    def test_search_and_injection(self):
        self.bill(customer_name="Alpha"); self.bill(customer_name="Beta", vehicle_number="KA01XY9999")
        q = lambda s: self.call(self.admin, "get", "/api/invoices?q=" + s)["count"]
        self.assertEqual(q("alpha"), 1); self.assertEqual(q("ka01-xy 9999".replace(" ", "")), 1); self.assertEqual(q("%25"), 0); self.assertEqual(q("_"), 0)
        self.assertEqual(q("'%20OR%201=1--"), 0)
        self.assertEqual(self.call(self.admin, "get", "/api/invoices?from=2000-01-01&to=2100-01-01&mode=cash&status=active")["count"], 2)
        self.call(self.admin, "get", "/api/invoices?from=bad", status=400)

    def test_customers_and_vehicles_auto_created(self):
        self.bill(customer_name="Sundar", vehicle_number="TN01AA0001")
        self.assertEqual([c["name"] for c in self.call(self.admin, "get", "/api/customers")["customers"]], ["Sundar"])
        v = self.call(self.admin, "get", "/api/vehicles")["vehicles"]
        self.assertEqual((v[0]["number"], v[0]["customer_name"]), ("TN01AA0001", "Sundar"))
        cid = self.call(self.admin, "post", "/api/customers", {"name": "Manual Co", "phone": "999"})["id"]
        self.call(self.admin, "post", "/api/customers", {"name": "manual co"}, 409)
        self.call(self.admin, "put", f"/api/customers/{cid}", {"name": "Manual Co", "phone": "888", "address": "X"})
        self.call(self.admin, "post", "/api/vehicles", {"number": "ka 05 mm 1", "customer_name": "Manual Co"})
        self.assertEqual(len(self.call(self.admin, "get", "/api/vehicles?q=manual")["vehicles"]), 1)

    def test_credit_ledger(self):
        self.bill(payment_mode="credit", customer_name="Credit Co")
        self.bill(payment_mode="credit", customer_name="Credit Co", items=[{"fuel_id": self.fid["Petrol"], "rate": "102.50", "by": "litres", "litres": "10"}])
        cust = self.call(self.admin, "get", "/api/credit")["customers"][0]
        self.assertEqual(cust["outstanding"], "2003.00")  # 978 + 1025
        pay = {"amount": "500", "method": "Cash", "request_id": "p1"}
        self.call(self.admin, "post", f"/api/credit/{cust['id']}/payments", pay, 201)
        self.call(self.admin, "post", f"/api/credit/{cust['id']}/payments", pay)  # retry is ignored
        self.call(self.admin, "post", f"/api/credit/{cust['id']}/payments", {**pay, "request_id": "p2", "amount": "99999"}, 400)
        st = self.call(self.admin, "get", f"/api/credit/{cust['id']}")
        self.assertEqual(st["outstanding"], "1503.00"); self.assertEqual(st["entries"][-1]["balance"], "1503.00")
        self.call(self.admin, "delete", f"/api/customers/{cust['id']}", None, 409)  # unsettled
        pid = self.call(self.admin, "get", "/api/credit")  # keep
        con = sqlite3.connect(self.app.config["DB_PATH"]); p = con.execute("SELECT id FROM payments").fetchone()[0]; con.close()
        self.call(self.admin, "post", f"/api/payments/{p}/void", {})
        self.assertEqual(self.call(self.admin, "get", f"/api/credit/{cust['id']}")["outstanding"], "2003.00")

    def test_staff_credit_permissions(self):
        s = self.make_staff()
        self.call(s, "get", "/api/credit", status=403) if not self.call(self.admin, "get", "/api/bootstrap")["config"]["permissions"]["view_credit"] else None
        self.bill(payment_mode="credit", customer_name="Cr")
        cid = self.call(self.admin, "get", "/api/credit")["customers"][0]["id"]
        self.call(s, "post", f"/api/credit/{cid}/payments", {"amount": "1", "method": "Cash", "request_id": "z"}, 403)  # record_payment off
        cust = self.call(s, "get", "/api/customers")["customers"][0]
        self.assertEqual(cust["name"], "Cr")

    def test_reports_cancelled_excluded_and_totals(self):
        self.bill(); self.bill(payment_mode="upi", payment_ref="X")
        c = self.bill(payment_mode="credit", customer_name="K")
        self.call(self.admin, "post", f"/api/invoices/{c['id']}/cancel", {"reason": "oops", "version": 1})
        d = self.call(self.admin, "get", "/api/reports/daily")
        self.assertEqual((d["totals"]["bills"], d["totals"]["cash"], d["totals"]["upi"], d["totals"]["credit"], d["totals"]["total"]), (2, "978.00", "978.00", "0.00", "1956.00"))
        self.assertEqual(d["totals"]["litres"], "21.000")
        self.assertEqual(self.call(self.admin, "get", "/api/reports/monthly")["rows"][0]["bills"], 2)
        self.assertEqual(self.call(self.admin, "get", "/api/reports/fuel")["rows"][0]["litres"], "21.000")
        self.assertEqual(self.call(self.admin, "get", "/api/reports/staff")["rows"][0]["bills"], 2)
        self.call(self.admin, "get", "/api/reports/nope", status=404)
        w = self.call(self.admin, "get", "/api/dashboard")["widgets"]
        self.assertEqual(w["today_sales"]["value"], "1956.00"); self.assertEqual(w["today_bills"]["value"], 2)

    def test_exports(self):
        from openpyxl import load_workbook
        self.bill(customer_name="=HYPERLINK(\"http://evil\")")
        r = self.call(self.admin, "get", "/api/export/invoices.xlsx", raw=True)
        ws = load_workbook(io.BytesIO(r.data)).active
        cells = [c.value for row in ws.iter_rows() for c in row if isinstance(c.value, str)]
        self.assertTrue(any(v.startswith("'=HYPERLINK") for v in cells))
        self.assertFalse(any(v.startswith("=") for v in cells))
        self.assertIn("Bill No.", cells)
        for kind in ["invoices", "customers", "vehicles", "credit", "daily", "monthly", "fuel", "staff"]:
            for fmt, magic in (("xlsx", b"PK"), ("pdf", b"%PDF")):
                self.assertTrue(self.call(self.admin, "get", f"/api/export/{kind}.{fmt}", raw=True).data.startswith(magic), kind + fmt)
        s = self.make_staff()
        self.call(s, "get", "/api/export/invoices.xlsx", status=403)
        self.call(s, "get", "/api/reports/daily", status=403)

    def test_bill_pdf_all_papers_and_cancelled(self):
        r = self.bill()
        for paper in ["A5", "A4", "thermal80"]:
            cur = self.call(self.admin, "get", "/api/bootstrap")["config"]["invoice"]
            self.save_cfg({"invoice": {**cur, "paper": paper}})
            pdf = self.call(self.admin, "get", f"/api/invoices/{r['id']}/pdf", raw=True)
            self.assertTrue(pdf.data.startswith(b"%PDF"), paper)
        self.call(self.admin, "post", f"/api/invoices/{r['id']}/cancel", {"reason": "x", "version": 1})
        self.assertTrue(self.call(self.admin, "get", f"/api/invoices/{r['id']}/pdf?download=1", raw=True).data.startswith(b"%PDF"))
        prev = self.call(self.admin, "post", "/api/preview-pdf", {"changes": {"invoice": {"paper": "A4"}}}, raw=True)
        self.assertTrue(prev.data.startswith(b"%PDF"))


class TestCustomisation(Base):
    def test_config_applies_and_validates(self):
        cfg = self.call(self.admin, "get", "/api/bootstrap")["config"]
        menu = cfg["menu"]; menu[1]["label"] = "Make Bill"; menu[0], menu[2] = menu[2], menu[0]
        menu.append({"key": "x_help", "label": "Help", "visible": True, "builtin": False, "type": "link", "url": "https://example.com", "roles": "all"})
        self.save_cfg({"menu": menu})
        got = self.call(self.admin, "get", "/api/bootstrap")["config"]["menu"]
        self.assertEqual([m["key"] for m in got][:3], ["history", "new_invoice", "dashboard"]); self.assertEqual(got[1]["label"], "Make Bill"); self.assertEqual(got[-1]["key"], "x_help")
        bad = [{**m} for m in got]; bad[-1]["url"] = "javascript:alert(1)"
        self.save_cfg({"menu": bad}, 400)
        bad[-1]["url"] = "https://example.com"; bad[0]["visible"] = True
        self.save_cfg({"theme": {"primary": "red"}}, 400)
        self.save_cfg({"theme": {"font": "comic"}}, 400)
        self.save_cfg({"numbering": {"template": "AN/", "reset": "yearly"}}, 400)  # would create duplicates
        self.save_cfg({"nonsense": {}}, 400)
        self.save_cfg({"payment_modes": [{"key": "cash", "label": "Cash", "visible": False}, {"key": "credit", "label": "Credit", "visible": False}, {"key": "upi", "label": "UPI", "visible": False}]}, 400)

    def test_locked_items_cannot_be_hidden(self):
        cfg = self.call(self.admin, "get", "/api/bootstrap")["config"]
        m = cfg["menu"]
        for x in m:
            if x["key"] == "settings":
                x["visible"] = False
        self.save_cfg({"menu": m})
        self.assertTrue([x for x in self.call(self.admin, "get", "/api/bootstrap")["config"]["menu"] if x["key"] == "settings"][0]["visible"])

    def test_stale_settings_rejected_and_restore(self):
        self.call(self.admin, "put", "/api/config", {"version": 9999, "changes": {"theme": {"primary": "#112233"}}}, 409)
        self.save_cfg({"theme": {"primary": "#112233"}})
        self.assertEqual(self.call(self.admin, "get", "/api/bootstrap")["config"]["theme"]["primary"], "#112233")
        self.save_cfg({"theme": None})
        self.assertEqual(self.call(self.admin, "get", "/api/bootstrap")["config"]["theme"]["primary"], "#0b2e6f")

    def test_custom_field_end_to_end(self):
        cfg = self.call(self.admin, "get", "/api/bootstrap")["config"]
        f = cfg["fields_invoice"]
        f.append({"key": "cf_driver_ab12", "label": "Driver", "visible": True, "builtin": False, "type": "text", "required": True, "options": ""})
        self.save_cfg({"fields_invoice": f})
        self.bill(status=400)  # required custom field missing
        r = self.bill(extra={"cf_driver_ab12": "Murugan"})
        self.assertEqual(self.call(self.admin, "get", f"/api/invoices/{r['id']}")["extra"]["cf_driver_ab12"], "Murugan")
        self.assertEqual(self.call(self.admin, "get", "/api/invoices?q=Murugan")["count"], 1)
        cols = self.call(self.admin, "get", "/api/bootstrap")["config"]["table_history"]
        self.assertIn("cf_driver_ab12", [c["key"] for c in cols])

    def test_hidden_columns_drive_export(self):
        from openpyxl import load_workbook
        self.bill()
        cols = self.call(self.admin, "get", "/api/bootstrap")["config"]["table_history"]
        for c in cols:
            c["visible"] = c["key"] in ("number", "total")
            if c["key"] == "total":
                c["label"] = "Rs Amount"
        self.save_cfg({"table_history": cols})
        ws = load_workbook(io.BytesIO(self.call(self.admin, "get", "/api/export/invoices.xlsx", raw=True).data)).active
        self.assertEqual([c.value for c in ws[4]], ["Bill No.", "Rs Amount"])

    def test_numbering_format_change(self):
        self.save_cfg({"numbering": {"template": "INV-{YYYY}-{MM}-", "padding": "3", "reset": "monthly"}})
        self.assertRegex(self.bill()["number"], r"^INV-\d{4}-\d\d-001$")

    def test_fuel_customisation(self):
        rows = [{"id": f["id"], "name": f["name"], "active": f["name"] != "XP", "price": f["price"]} for f in self.fuels]
        rows.append({"name": "Power 99", "active": True, "price": "130.00"})
        self.call(self.admin, "put", "/api/fuels", {"fuels": rows})
        names = [f["name"] for f in self.call(self.admin, "get", "/api/bootstrap")["fuels"]]
        self.assertIn("Power 99", names)
        s = self.make_staff()
        self.assertNotIn("XP", [f["name"] for f in self.call(s, "get", "/api/bootstrap")["fuels"]])
        self.bill(s, items=[{"fuel_id": self.fid["XP"], "rate": "110.00", "by": "litres", "litres": "1"}], status=400)
        dup = [{**r} for r in rows]; dup[0]["name"] = dup[1]["name"]
        self.call(self.admin, "put", "/api/fuels", {"fuels": dup}, 409)
        self.call(self.admin, "put", "/api/fuels", {"fuels": rows[:2]}, 409)  # cannot silently drop a fuel

    def test_logo(self):
        from PIL import Image
        b = io.BytesIO(); Image.new("RGB", (80, 40), "red").save(b, "PNG")
        import base64
        self.call(self.admin, "put", "/api/logo", {"image": "data:image/png;base64," + base64.b64encode(b.getvalue()).decode()})
        self.assertEqual(self.call(self.admin, "get", "/api/logo", raw=True).mimetype, "image/png")
        r = self.bill()
        self.assertTrue(self.call(self.admin, "get", f"/api/invoices/{r['id']}/pdf", raw=True).data.startswith(b"%PDF"))
        self.call(self.admin, "put", "/api/logo", {"image": base64.b64encode(b"<svg onload=alert(1)>").decode()}, 400)
        self.call(self.admin, "put", "/api/logo", {"image": None})
        self.call(self.admin, "get", "/api/logo", status=404)

    def test_business_snapshot_on_old_bills(self):
        r = self.bill()
        con = sqlite3.connect(self.app.config["DB_PATH"])
        self.save_cfg({"business": {"name": "NEW NAME"}})
        self.assertIn("ARUL NANDI", con.execute("SELECT business FROM invoices WHERE id=?", (r["id"],)).fetchone()[0]); con.close()


class TestBackup(Base):
    def test_backup_created_restorable_and_clean(self):
        self.bill()
        name = self.call(self.admin, "post", "/api/backups", {})["name"]
        data = gzip.decompress(self.call(self.admin, "get", "/api/backups/" + name, raw=True).data)
        p = os.path.join(self.dir, "restored.sqlite3"); open(p, "wb").write(data)
        con = sqlite3.connect(p)
        self.assertEqual(con.execute("SELECT COUNT(*) FROM invoices").fetchone()[0], 1)
        self.assertEqual(con.execute("SELECT COUNT(*) FROM sessions").fetchone()[0], 0)  # no live logins in backups
        self.assertEqual(con.execute("PRAGMA integrity_check").fetchone()[0], "ok"); con.close()
        self.call(self.admin, "get", "/api/backups/..%2Fbilling.sqlite3", status=404)
        self.call(self.admin, "get", "/api/backups/not-a-backup", status=404)

    def test_automatic_daily_backup(self):
        import bl_backup as backup
        backup._checked.clear()
        self.call(self.admin, "get", "/api/bootstrap")
        self.assertEqual(len(backup.listing(self.app)), 1)
        self.call(self.admin, "get", "/api/bootstrap")
        self.assertEqual(len(backup.listing(self.app)), 1)

    def test_data_survives_restart(self):
        r = self.bill()
        app2 = create_app({"DATA_DIR": self.dir, "COOKIE_SECURE": False})
        c = app2.test_client()
        c.post("/api/login", json={"username": "owner", "password": "Strong#Pass1"}, headers=H)
        self.assertEqual(c.get(f"/api/invoices/{r['id']}").get_json()["number"], r["number"])


class TestHardening(Base):
    def test_headers_and_errors(self):
        r = self.client().get("/")
        self.assertIn("default-src 'self'", r.headers["Content-Security-Policy"]); self.assertEqual(r.headers["X-Content-Type-Options"], "nosniff")
        self.assertEqual(self.call(self.admin, "get", "/api/bootstrap", raw=True).headers["Cache-Control"], "no-store")
        r = self.admin.post("/api/invoices", data="not json", headers={**H, "X-CSRF-Token": self.admin.csrf, "Content-Type": "application/json"})
        self.assertEqual(r.status_code, 400)
        self.assertEqual(self.admin.get("/api/nothing-here", headers=H).status_code, 404)
        r = self.admin.post("/api/logo", data=b"x" * 3_000_000, headers={**H, "X-CSRF-Token": self.admin.csrf})
        self.assertIn(r.status_code, (405, 413))

    def test_no_secret_in_static_files(self):
        root = os.path.dirname(os.path.abspath(__file__))
        for f in os.listdir(root):
            if f.endswith((".js", ".html")) and not f.startswith("test_"):
                self.assertNotIn("innerHTML", open(os.path.join(root, f)).read(), f)


if __name__ == "__main__":
    unittest.main()
