"""Use a real X11 desktop capture, the actual command/dispatcher flow and a local report.
Only the external model response is stubbed. Never sends data outside the runner.
"""
import base64
import io
import json
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from PIL import Image
from playwright.sync_api import sync_playwright, expect
from assistant.config import CaptureRegion
from assistant.db.store import Store
from assistant.dispatcher import Dispatcher
from assistant.processes.base import ProcessManager
from assistant.queue import ActionQueue
from assistant.stdin_cmd import parse_stdin_line
from assistant.review import read_project, render_report
from tests.conftest import make_settings

OUT=Path("review-evidence")
OUT.mkdir(exist_ok=True)
def capture(page,name):
    assert page.evaluate("document.documentElement.scrollWidth<=innerWidth+2")
    data=page.screenshot(path=str(OUT/(name+".jpg")),type="jpeg",quality=85,full_page=True)

def wait_for(predicate):
    until=time.monotonic()+12
    while time.monotonic()<until:
        if predicate():return
        time.sleep(.05)
    raise AssertionError("Queued action did not reach expected persisted state")
class Responses:
    def __init__(self):self.calls=[]
    def create(self,**kwargs):
        images=[]
        def walk(value):
            if isinstance(value,dict):
                if value.get("type")=="input_image" and isinstance(value.get("image_url"),str):images.append(value["image_url"])
                for v in value.values():walk(v)
            elif isinstance(value,list):
                for v in value:walk(v)
        walk(kwargs)
        for url in images:
            with Image.open(io.BytesIO(base64.b64decode(url.split(",",1)[1]))) as im:
                assert im.width>100 and im.height>100
        self.calls.append({"images":len(images)})
        answers=["Conditional probability restricts the sample space to the known condition.","Divide the probability of both events by the probability of the condition.","Independent events satisfy P(A and B) = P(A) × P(B)."]
        answer=answers[min(len(self.calls)-1,len(answers)-1)]
        class Reply:
            output_text=answer
            usage={"input_tokens":10,"output_tokens":5,"total_tokens":15}
        return Reply()
class Client:
    def __init__(self):self.responses=Responses()

with tempfile.TemporaryDirectory() as tmp,sync_playwright() as pw:
    root=Path(tmp);settings=make_settings(root,region=CaptureRegion(0,0,1000,700),llm_timeout_seconds=10)
    from assistant.media.capture import capture_region
    def display(title,content):
        program = '''
import sys
import tkinter as tk
root=tk.Tk()
root.overrideredirect(True)
root.geometry("1280x900+0+0")
root.configure(bg="#f4f1fc")
root.attributes("-topmost", True)
tk.Label(root,text="PROBABILITY STUDY MATERIAL",bg="#51418a",fg="white",font=("DejaVu Sans",22,"bold"),anchor="w",padx=45,pady=35).pack(fill="x")
tk.Label(root,text=sys.argv[1],bg="#f4f1fc",fg="#252036",font=("DejaVu Sans",31,"bold"),anchor="w",padx=45,pady=24).pack(fill="x")
tk.Label(root,text=sys.argv[2],wraplength=870,bg="#f4f1fc",fg="#252036",font=("DejaVu Sans",22),anchor="w",justify="left",padx=45,pady=22).pack(fill="x")
root.update_idletasks()
root.lift()
root.mainloop()
'''
        child=subprocess.Popen(["/usr/bin/python3","-c",program,title,content])
        def visible():
            if child.poll() is not None:raise RuntimeError("Study source display terminated")
            with Image.open(io.BytesIO(capture_region(settings.region))) as im:
                return sum(1 for r,g,b in im.convert("RGB").resize((100,70)).getdata() if abs(r-81)<12 and abs(g-65)<12 and abs(b-138)<12)>100
        try:wait_for(visible)
        except Exception:
            child.terminate();child.wait(timeout=5);raise
        return child
    source=display("Conditional probability","P(A | B) = P(A ∩ B) / P(B)\nRestrict the sample space to the given condition.")
    store=Store(settings.memory_db);queue=ActionQueue();client=Client()
    manager=ProcessManager(settings,store,client,queue)
    dispatcher=Dispatcher(queue,manager);dispatcher.start()
    try:
        def send(command):
            action=parse_stdin_line(command);assert action is not None;queue.enqueue(action)
        def count(kind):
            p,g=store.get_active()
            return sum(t["kind"]==kind and t["status"] in {"success","uncertain"} for t in store.turns_for_group(g,limit=50)) if g else 0
        send(":newproject Introduction to probability")
        wait_for(lambda:store.get_active()[0] is not None)
        project,group=store.get_active()
        send(":capture");wait_for(lambda:count("capture")==1 and manager.state=="idle")
        first=store.latest_answer_turn(group);assert first["image_count"]==1 and first["bytes_uploaded"]>100
        assert first["delivered_clipboard"]
        path=settings.capture_dir/first["image_paths"][0]
        with Image.open(path) as img:
            assert img.size==(1000,700)
            pixels=img.convert("RGB")
            # The purple study material was physically displayed on the X11 desktop.
            assert any(abs(r-81)<12 and abs(g-65)<12 and abs(b-138)<12 for r,g,b in pixels.resize((100,70)).getdata())
            img.convert("RGB").save(OUT/"captured-desktop.jpg",quality=85)
        send(":followup How does the denominator change?")
        wait_for(lambda:count("followup")==1 and manager.state=="idle")
        send(":note Revisit the difference between P(A | B) and P(B | A).")
        wait_for(lambda:count("note")==1)
        send(":newquestion");wait_for(lambda:store.get_active()[1]!=group)
        second=store.get_active()[1]
        source.terminate();source.wait(timeout=5)
        source=display("Independent events","P(A and B) = P(A) × P(B)")
        send(":capture");wait_for(lambda:count("capture")==1 and manager.state=="idle")
        send(":newproject Unrelated project")
        wait_for(lambda:store.get_active()[0]!=project)
        send(":note PRIVATE OTHER PROJECT")
        wait_for(lambda:count("note")==1)
        assert len(client.responses.calls)==3 and client.responses.calls[0]["images"]==1 and client.responses.calls[2]["images"]==1
    finally:
        dispatcher.stop();store.close();source.terminate();source.wait(timeout=5)
    # Use the actual CLI, not the manually populated demo path.
    path=root/"private-review.html"
    subprocess.run([sys.executable,"-m","assistant.review","--database",str(settings.memory_db),"--project",project,"--output",str(path)],check=True)
    data=read_project(settings.memory_db,project)
    assert len(data["groups"])==2 and len(data["turns"])==4
    assert "PRIVATE OTHER PROJECT" not in path.read_text(encoding="utf-8")
    assert "PRIVATE OTHER PROJECT" not in json.dumps(data)
    # Keep this demonstration labelled as simulated model output even though
    # screen capture, command handling, persistence and the export are real.
    data["demo"]=True
    data["demo_note"]="Verification session: actual desktop capture and persisted command history; external model responses are simulated."
    demo=root/"verified-review.html";render_report(data,demo)
    browser=pw.chromium.launch()
    page=browser.new_page(viewport={"width":1440,"height":900})
    errors=[];page.on("pageerror",lambda e:errors.append(str(e)));page.route("http**/*",lambda route:route.abort())
    page.goto(demo.resolve().as_uri())
    expect(page.locator("#count")).to_have_text("4 matching turns")
    expect(page.locator("#group-list button").nth(1)).to_have_text("Question 1")
    expect(page.locator("#group-list button").nth(2)).to_have_text("Question 2")
    page.locator("#group-list button").nth(1).click()
    expect(page.locator("#count")).to_have_text("3 matching turns")
    capture(page,"study")
    page.locator("#query").fill("denominator");expect(page.locator("#count")).to_have_text("1 matching turns")
    page.locator("#query").fill("");page.locator("#kind").select_option("note")
    expect(page.locator("#count")).to_have_text("1 matching turns")
    capture(page,"notes")
    page.locator("#kind").select_option("")
    page.set_viewport_size({"width":390,"height":844});capture(page,"mobile")
    assert not errors,errors
    # Show actual captured display as distinct evidence.

    browser.close()
print("Actual X11 capture → dispatcher → mocked model → SQLite → CLI export → Chromium review passed")
