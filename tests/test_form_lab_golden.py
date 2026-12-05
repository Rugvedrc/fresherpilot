"""python -m tests.test_form_lab_golden : prove the FORM LAB widgets work for a PERSON (scripted clicks/typing, no runner), so a lab failure
is always the runner's fault, never the lab's."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from playwright.sync_api import sync_playwright  # noqa: E402
from tests.mock_portals.server import start  # noqa: E402

fails = 0


def ok(name, cond, got=None):
    global fails
    fails += not cond
    print(("ok   " if cond else "FAIL ") + name + ("" if cond else f"  got={got!r}"))


def vals(page):
    return page.evaluate("() => JSON.parse(JSON.stringify(LAB.values))")


srv, base = start(0)
pdf = next(iter(sorted((ROOT / "users").glob("*/*Resume.pdf"))))
with sync_playwright() as p:
    b = p.chromium.launch(headless=True)
    pg = b.new_page(viewport={"width": 1366, "height": 850})

    pg.goto(base + "/lab/custom_lists"); pg.wait_for_timeout(900)
    pg.get_by_label("Country *").click()                       # virtualized list: scroll until India is drawn, click it
    for _ in range(40):
        row = pg.get_by_role("option", name="India", exact=True)
        if row.count():
            row.click(); break
        pg.locator("[role=listbox]").evaluate("u => u.scrollTop += 200"); pg.wait_for_timeout(80)
    ok("virtual list -> India", vals(pg).get("c_country") == "India", vals(pg).get("c_country"))
    pg.get_by_label("Country phone code *").click(); pg.get_by_role("searchbox").fill("Ind")
    pg.get_by_role("option", name="India (+91)").click()
    ok("popup with own search -> India (+91)", vals(pg).get("c_code") == "India (+91)", vals(pg).get("c_code"))

    pg.goto(base + "/lab/typeahead"); pg.wait_for_timeout(900)
    box = pg.get_by_role("combobox").nth(2)                     # async college search
    box.click(); box.press_sequentially("Aurangabad", delay=20); pg.wait_for_timeout(1300)
    pg.get_by_role("option", name="Government Engineering College, Aurangabad").click()
    ok("async search -> college", vals(pg).get("t_async") == "Government Engineering College, Aurangabad", vals(pg).get("t_async"))
    box = pg.get_by_role("combobox").nth(3)                     # search only on Enter
    box.click(); box.type("Information Tech"); pg.wait_for_timeout(300)
    ok("enter-only: nothing before Enter", pg.get_by_role("option").count() == 0)
    box.press("Enter"); pg.get_by_role("option", name="Information Technology", exact=True).click()
    ok("enter-only -> IT", vals(pg).get("t_enter") == "Information Technology", vals(pg).get("t_enter"))
    box = pg.get_by_role("combobox").nth(5)                     # pick-only: typed text alone is NOT a value
    box.click(); box.type("Pune"); pg.keyboard.press("Tab"); pg.wait_for_timeout(300)
    ok("pick-only: typed text is not a value", vals(pg).get("t_pickonly") == "", vals(pg).get("t_pickonly"))

    pg.goto(base + "/lab/nested"); pg.wait_for_timeout(900)
    pg.get_by_label("Country *").select_option("India"); pg.wait_for_timeout(900)
    pg.get_by_label("State *").select_option("Maharashtra"); pg.wait_for_timeout(900)
    pg.get_by_label("City *").select_option("Pune")
    v = vals(pg)
    ok("dependent selects", (v.get("dep_country"), v.get("dep_state"), v.get("dep_city")) == ("India", "Maharashtra", "Pune"), v)
    pg.get_by_label("Area of study *").click(); pg.get_by_role("option", name="Engineering ›").click(); pg.wait_for_timeout(100)
    pg.get_by_role("option", name="Information Technology").click()
    ok("nested tree -> IT", vals(pg).get("n_tree") == "Information Technology", vals(pg).get("n_tree"))

    pg.goto(base + "/lab/dates"); pg.wait_for_timeout(900)
    pg.get_by_label("Earliest start date *").click(); pg.get_by_role("button", name="Next month").click()
    pg.get_by_role("gridcell", name="15").first.click() if pg.get_by_role("gridcell", name="15").count() else pg.locator("[role=gridcell]:not([disabled])").first.click()
    ok("calendar -> a future date", bool(vals(pg).get("d_cal")), vals(pg).get("d_cal"))
    pg.get_by_label("Date of birth (DD/MM/YYYY) *").press_sequentially("02022004")
    ok("masked date", vals(pg).get("d_mask") == "02/02/2004", vals(pg).get("d_mask"))
    g = pg.locator("[role=group]").first
    g.get_by_label("Day").select_option("2"); g.get_by_label("Month").select_option("February"); g.get_by_label("Year").select_option("2004")
    ok("day/month/year selects", vals(pg).get("d_sel") == "2004-02-02", vals(pg).get("d_sel"))

    pg.goto(base + "/lab/uploads"); pg.wait_for_timeout(900)
    with pg.expect_file_chooser() as fc:
        pg.get_by_role("link", name="browse").click()
    fc.value.set_files(str(pdf))
    ok("drop zone via 'browse'", str(vals(pg).get("f_drop", "")).endswith(".pdf"), vals(pg).get("f_drop"))
    with pg.expect_file_chooser() as fc:
        pg.get_by_role("button", name="Upload resume").click()
    fc.value.set_files(str(pdf))
    ok("hidden input + button", str(vals(pg).get("f_button", "")).endswith(".pdf"), vals(pg).get("f_button"))

    pg.goto(base + "/lab/modal"); pg.wait_for_timeout(900)
    ok("modal open on load", pg.get_by_role("dialog").count() == 1)
    pg.keyboard.press("Escape"); pg.wait_for_timeout(200)
    ok("Escape closes the modal (the trap)", pg.get_by_role("dialog").count() == 0)

    pg.goto(base + "/lab/special"); pg.wait_for_timeout(900)
    pg.frame_locator("iframe[title='Email']").get_by_label("Email *").fill("a@b.co")
    ok("iframe field reaches the page", vals(pg).get("s_iframe") == "a@b.co", vals(pg).get("s_iframe"))
    # ---- batch 2
    pg.goto(base + "/lab/conditional"); pg.wait_for_timeout(900)
    pg.locator("[role=radiogroup]").first.get_by_label("Yes").check(); pg.wait_for_timeout(100)
    pg.get_by_label("Which cities would you relocate to? *").fill("Pune, Mumbai")
    ok("conditional: Yes reveals a follow-up", vals(pg).get("c_reloc_more") == "Pune, Mumbai", vals(pg))
    pg.goto(base + "/lab/rare_widgets"); pg.wait_for_timeout(900)
    pg.get_by_label("Preferred locations (hold Ctrl to pick several) *").select_option(["Pune", "Mumbai"])
    ok("native multi-select", sorted(vals(pg).get("w_multi") or []) == ["Mumbai", "Pune"], vals(pg).get("w_multi"))
    pg.get_by_role("radio", name="4 stars").click()
    ok("stars", vals(pg).get("w_stars") == "4", vals(pg).get("w_stars"))
    for _ in range(3):
        pg.get_by_role("button", name="Decrease").click()
    ok("stepper to 0", vals(pg).get("w_step") == "0", vals(pg).get("w_step"))
    pg.get_by_label("Preferred interview time *").fill("11:00")
    ok("time", vals(pg).get("w_time") == "11:00", vals(pg).get("w_time"))
    pg.locator(".select2-selection").click(); pg.locator(".select2-search__field").fill("Ind")
    pg.locator(".select2-results__option", has_text="India").first.dispatch_event("mouseup")
    ok("select2", vals(pg).get("w_s2") == "India", vals(pg).get("w_s2"))
    pg.locator("div[role=button][aria-haspopup=listbox]").click(); pg.get_by_role("option", name="Bachelor of Engineering (B.E.)").click()
    ok("MUI select", vals(pg).get("w_mui") == "Bachelor of Engineering (B.E.)", vals(pg).get("w_mui"))
    pg.get_by_label("Python").check(); ok("at-least-2: one is not enough", vals(pg).get("w_atleast") == [], vals(pg).get("w_atleast"))
    pg.get_by_label("SQL").check(); ok("at-least-2: two", vals(pg).get("w_atleast") == ["Python", "SQL"], vals(pg).get("w_atleast"))
    pg.goto(base + "/lab/account"); pg.wait_for_timeout(900)
    pg.get_by_label("Create password *").fill("Abcdef1!x"); pg.get_by_label("Confirm password *").fill("Abcdef1!x")
    ok("password + confirm", vals(pg).get("a_pw") == "set", vals(pg).get("a_pw"))
    pg.goto(base + "/lab/editors"); pg.wait_for_timeout(1200)
    fr = pg.frame_locator("iframe[title='Cover letter editor']"); fr.locator("body").click(); fr.locator("body").press_sequentially("Hello team, I am applying for this role.")
    ok("rich text in an iframe", "applying" in str(vals(pg).get("r_cover")), vals(pg).get("r_cover"))
    pg.get_by_role("button", name="Type your signature instead").click(); pg.get_by_label("Type your full name as signature *").fill("Test Person")
    ok("typed signature", vals(pg).get("r_sig") == "Test Person", vals(pg).get("r_sig"))
    pg.goto(base + "/lab/overlays"); pg.wait_for_timeout(1200)
    ok("cookie banner covers the page", pg.get_by_role("dialog", name="Cookie consent").count() == 1)
    pg.goto(base + "/lab/wizard"); pg.wait_for_timeout(900)
    pg.get_by_label("First name *").fill("Test"); pg.get_by_role("textbox").nth(1).fill("9000000001"); pg.get_by_role("button", name="Next").click(); pg.wait_for_timeout(200)
    ok("wizard step 2 shown", "Step 2 of 3" in pg.inner_text("body"))
    pg.goto(base + "/lab/checks"); pg.wait_for_timeout(900)
    pg.get_by_role("button", name="Submit application").click(); pg.wait_for_timeout(200)
    ok("errors only after Submit", "This field is required" in pg.inner_text("body"))
    b.close()
srv.shutdown()
print("all passed" if not fails else f"{fails} FAILED")
