from pathlib import Path
import base64
from playwright.sync_api import sync_playwright, expect
from assistant.review import example_project,render_report
out=Path("review-evidence")
out.mkdir(exist_ok=True)
path=out/"study.html"
render_report(example_project(),path)
def capture(page,name):
    assert page.evaluate("document.documentElement.scrollWidth<=innerWidth+2")
    data=page.screenshot(path=str(out/(name+".jpg")),type="jpeg",quality=82,full_page=True)
    encoded=base64.b64encode(data).decode()
    for i in range(0,len(encoded),6000):print(f"CAPTURE {name} {i} {encoded[i:i+6000]}")
with sync_playwright() as p:
    b=p.chromium.launch()
    page=b.new_page(viewport={"width":1440,"height":900})
    errors=[]
    page.on("pageerror",lambda e:errors.append(str(e)))
    page.route("http**/*",lambda route:route.abort())
    page.goto(path.resolve().as_uri())
    expect(page.locator("#count")).to_have_text("4 matching turns")
    page.get_by_role("button",name="Conditional probability").click()
    expect(page.locator("#count")).to_have_text("3 matching turns")
    capture(page,"study")
    page.locator("#query").fill("denominator")
    expect(page.locator("#count")).to_have_text("1 matching turns")
    page.locator("#query").fill("")
    page.locator("#kind").select_option("note")
    expect(page.locator("#count")).to_have_text("1 matching turns")
    capture(page,"notes")
    page.locator("#kind").select_option("")
    page.set_viewport_size({"width":390,"height":844})
    capture(page,"mobile")
    assert not errors,errors
    b.close()
print("Study review browser checks passed")
